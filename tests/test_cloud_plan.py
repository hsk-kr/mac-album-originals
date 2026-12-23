"""Tests for the pure planning part of the iCloud move."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from photo_offload.cloud_plan import (
    MoveRecord,
    PartSpec,
    all_present,
    assign_names,
    load_records,
    parts_for,
    save_records,
    with_record,
)


class PartsForTests(unittest.TestCase):
    def test_plain_photo_has_only_original(self):
        versions = {"original": {"filename": "IMG_1.JPG", "size": 10}, "thumb": {"size": 1}}
        self.assertEqual(parts_for("IMG_1.JPG", versions), (PartSpec("original", "IMG_1.JPG", 10),))

    def test_live_photo_keeps_video_half(self):
        versions = {
            "original": {"filename": "IMG_2.HEIC", "size": 10},
            "original_video": {"filename": "IMG_2.MOV", "size": 30},
        }
        self.assertEqual(
            parts_for("IMG_2.HEIC", versions),
            (PartSpec("original", "IMG_2.HEIC", 10), PartSpec("original_video", "IMG_2.MOV", 30)),
        )

    def test_missing_filename_falls_back_to_asset_name(self):
        versions = {"original": {"size": 5}, "original_video": {"size": 7}}
        names = [p.name for p in parts_for("IMG_3.HEIC", versions)]
        self.assertEqual(names, ["IMG_3.HEIC", "IMG_3.MOV"])

    def test_missing_size_is_rejected(self):
        with self.assertRaises(ValueError):
            parts_for("IMG_4.JPG", {"original": {"filename": "IMG_4.JPG"}})


class AssignNamesTests(unittest.TestCase):
    def test_free_names_are_kept(self):
        parts = (PartSpec("original", "IMG_1.HEIC", 1),)
        self.assertEqual(assign_names(parts, "ABCDEF12-XX", set()), ("IMG_1.HEIC",))

    def test_clash_suffixes_every_part_with_asset_id(self):
        parts = (PartSpec("original", "IMG_1.HEIC", 1), PartSpec("original_video", "IMG_1.MOV", 2))
        self.assertEqual(
            assign_names(parts, "ABCDEF12-XX", {"IMG_1.HEIC"}),
            ("IMG_1_ABCDEF12.HEIC", "IMG_1_ABCDEF12.MOV"),
        )

    def test_clash_is_case_insensitive(self):
        parts = (PartSpec("original", "IMG_1.HEIC", 1),)
        self.assertEqual(assign_names(parts, "ABCDEF12", {"img_1.heic"}), ("IMG_1_ABCDEF12.HEIC",))


class AllPresentTests(unittest.TestCase):
    def test_every_part_at_full_size(self):
        self.assertTrue(all_present(("a", "b"), (1, 2), {"a": 1, "b": 2}))

    def test_short_upload_blocks_delete(self):
        self.assertFalse(all_present(("a", "b"), (1, 2), {"a": 1, "b": 1}))

    def test_missing_part_blocks_delete(self):
        self.assertFalse(all_present(("a",), (1, 2), {"a": 1}))


class RecordStoreTests(unittest.TestCase):
    def test_round_trip_keeps_legacy_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "move.json"
            path.write_text(json.dumps({"done": {"A": {"uploaded": True, "deleted": True, "name": "a", "size": 1}}}))
            records = load_records(path)
            updated = with_record(records, "B", MoveRecord(uploaded=True, deleted=False, name="b", size=2, files=("b",)))
            save_records(path, updated)
            again = load_records(path)
            self.assertTrue(again["A"].deleted)
            self.assertEqual(again["B"].files, ("b",))
            self.assertNotIn("B", records)

    def test_missing_file_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load_records(Path(tmp) / "none.json"), {})


if __name__ == "__main__":
    unittest.main()
