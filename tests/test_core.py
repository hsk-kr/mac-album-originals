"""Tests for planning, file checks, and small helpers."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from photo_offload.errors import DownloadError, UserError
from photo_offload.files import (
    PARTIAL_SUFFIX,
    assert_dest_outside_library,
    clean_partials,
    exclusive_lock,
    publish_file,
)
from photo_offload.icloud import classify_flags
from photo_offload.library import Asset
from photo_offload.planning import plan_transfers, preferred_name, sanitize_filename, space_shortfall, status_counts
from photo_offload.quality import dimension_suffix, image_dimensions, tiny_png
from photo_offload.resources import (
    ALTERNATE,
    FULL_PHOTO,
    PHOTO,
    VIDEO,
    ResourceInfo,
    candidate_order,
    is_known_preview,
)
from photo_offload.retry import run_attempts
from photo_offload.state import State
from photo_offload.text import fmt_bytes


def asset(uuid: str, filename: str, size: int, kind: str = "photo") -> Asset:
    return Asset(uuid, kind, filename, filename, size, 100, 80, 1.0)


class TextTests(unittest.TestCase):
    def test_formats_units(self):
        self.assertEqual(fmt_bytes(0), "0 B")
        self.assertEqual(fmt_bytes(1023), "1023 B")
        self.assertEqual(fmt_bytes(1536), "1.5 KB")
        self.assertEqual(fmt_bytes(1024 * 1024), "1.0 MB")


class ResourceTests(unittest.TestCase):
    def test_exact_original_comes_before_a_larger_sidecar_and_a_preview(self):
        infos = [
            ResourceInfo(PHOTO, 100_000),
            ResourceInfo(ALTERNATE, 5_000_000),
            ResourceInfo(FULL_PHOTO, 5_000_000),
        ]
        order = candidate_order("photo", infos, 5_000_000)
        self.assertEqual(order[0], 1)
        self.assertTrue(is_known_preview(infos[0], 5_000_000))
        self.assertFalse(is_known_preview(infos[1], 5_000_000))

    def test_unknown_size_is_tried_before_a_known_preview(self):
        infos = [
            ResourceInfo(FULL_PHOTO, 80_000),
            ResourceInfo(PHOTO, 0),
        ]
        self.assertEqual(candidate_order("photo", infos, 4_000_000), [1, 0])

    def test_photo_type_wins_when_sizes_match(self):
        infos = [
            ResourceInfo(FULL_PHOTO, 500),
            ResourceInfo(PHOTO, 500),
        ]
        self.assertEqual(candidate_order("photo", infos, 500)[0], 1)

    def test_video_ignores_photo_resources(self):
        infos = [ResourceInfo(PHOTO, 50), ResourceInfo(VIDEO, 80)]
        self.assertEqual(candidate_order("video", infos, 80), [1])


class PlanningTests(unittest.TestCase):
    def test_sanitize_replaces_path_characters(self):
        self.assertEqual(sanitize_filename("a/b:c"), "a_b_c")
        self.assertEqual(preferred_name("", "abc"), "abc")

    def test_skips_a_recorded_file_of_the_original_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            photo = asset("u1", "IMG_0001.JPG", 4)
            (dest / "kept.JPG").write_bytes(b"abcd")
            plans = plan_transfers([photo], dest, {"u1": "kept.JPG"})
            self.assertEqual(plans[0].action, "skip")
            self.assertEqual(plans[0].dest_name, "kept.JPG")

    def test_refetches_a_recorded_file_when_it_is_short(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            photo = asset("u1", "IMG_0001.JPG", 4)
            (dest / "kept.JPG").write_bytes(b"ab")
            plans = plan_transfers([photo], dest, {"u1": "kept.JPG"})
            self.assertEqual(plans[0].action, "fetch")
            self.assertEqual(plans[0].dest_name, "kept.JPG")

    def test_adopts_a_unique_matching_file_and_leaves_a_different_one_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            good = asset("u1", "IMG_0001.JPG", 4)
            other = asset("u2", "IMG_0002.JPG", 6)
            (dest / "IMG_0001.JPG").write_bytes(b"abcd")
            (dest / "IMG_0002.JPG").write_bytes(b"short")
            plans = plan_transfers([good, other], dest, {})
            self.assertEqual(plans[0].action, "skip")
            self.assertTrue(plans[0].record_existing)
            self.assertEqual(plans[1].action, "fetch")
            self.assertEqual(plans[1].dest_name, "IMG_0002 2.JPG")
            self.assertIn("new name", plans[1].reason)

    def test_duplicate_names_do_not_claim_one_file_for_both_photos(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            first = asset("u1", "IMG_0001.JPG", 4)
            second = asset("u2", "IMG_0001.JPG", 4)
            (dest / "IMG_0001.JPG").write_bytes(b"abcd")
            plans = plan_transfers([first, second], dest, {})
            self.assertEqual(plans[0].action, "fetch")
            self.assertEqual(plans[0].dest_name, "IMG_0001 2.JPG")
            self.assertEqual(plans[1].dest_name, "IMG_0001 3.JPG")

    def test_space_cushion(self):
        self.assertEqual(space_shortfall(100, 50, cushion=10), 60)
        self.assertEqual(space_shortfall(100, 1000, cushion=10), 0)

    def test_status_counts_missing_and_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            photo = asset("u1", "IMG_0001.JPG", 4)
            (dest / "IMG_0001.JPG").write_bytes(b"abcd")
            plans = plan_transfers([photo, asset("u2", "IMG_0002.JPG", 4)], dest, {})
            counts = status_counts(plans, dest, lambda _path: "uploaded")
            self.assertEqual(counts["present"], 1)
            self.assertEqual(counts["missing"], 1)
            self.assertEqual(counts["uploaded"], 1)


class FileTests(unittest.TestCase):
    def test_publish_replaces_only_the_finished_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.bin"
            src.write_bytes(b"original-bytes")
            dest = root / "out" / "IMG.JPG"
            publish_file(src, dest)
            self.assertEqual(dest.read_bytes(), b"original-bytes")
            self.assertEqual(list(dest.parent.glob(f"*{PARTIAL_SUFFIX}")), [])

    def test_clean_partials_leaves_finished_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / f"IMG.JPG{PARTIAL_SUFFIX}").write_bytes(b"half")
            (root / "IMG.JPG").write_bytes(b"full")
            clean_partials(root)
            self.assertTrue((root / "IMG.JPG").is_file())
            self.assertFalse((root / f"IMG.JPG{PARTIAL_SUFFIX}").exists())

    def test_refuses_a_folder_inside_the_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "Photos Library.photoslibrary"
            library.mkdir()
            with self.assertRaises(UserError):
                assert_dest_outside_library(library / "originals" / "export", library)

    def test_second_lock_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.lock"
            with exclusive_lock(path):
                with self.assertRaises(UserError):
                    with exclusive_lock(path):
                        pass


class StateTests(unittest.TestCase):
    def test_record_then_replace(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "dest"
            with State(Path(tmp) / "state.sqlite") as state:
                state.record("u1", dest, "a.JPG", 4)
                state.record("u1", dest, "b.JPG", 8)
                self.assertEqual(state.names_for(dest), {"u1": "b.JPG"})
                self.assertEqual(state.names_for(dest / "other"), {})


class RetryTests(unittest.TestCase):
    def test_retries_then_succeeds(self):
        calls = {"n": 0}
        delays = []

        def action():
            calls["n"] += 1
            if calls["n"] < 3:
                raise DownloadError("dropped")

        run_attempts(action, 4, delays.append, lambda *_args: None)
        self.assertEqual(calls["n"], 3)
        self.assertEqual(delays, [5, 10])

    def test_permanent_failure_does_not_sleep(self):
        delays = []

        def action():
            raise DownloadError("preview", retryable=False)

        with self.assertRaises(DownloadError):
            run_attempts(action, 4, delays.append, lambda *_args: None)
        self.assertEqual(delays, [])


class QualityTests(unittest.TestCase):
    def test_reads_png_dimensions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tiny.png"
            path.write_bytes(tiny_png(2, 3))
            self.assertEqual(image_dimensions(path), (2, 3))
            self.assertIn("2x3", dimension_suffix(path, 4032, 3024))


class CloudTests(unittest.TestCase):
    def test_classify_upload_flags(self):
        self.assertEqual(classify_flags(False, False, False, None), "local")
        self.assertEqual(classify_flags(True, True, False, None), "uploaded")
        self.assertEqual(classify_flags(True, False, True, None), "uploading")
        self.assertEqual(classify_flags(True, False, False, None), "pending")
        self.assertEqual(classify_flags(True, False, False, "quota"), "error")


if __name__ == "__main__":
    unittest.main()
