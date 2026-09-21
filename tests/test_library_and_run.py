"""Library queries and the copy run, using a stand-in Photos database."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from photo_offload.commands import execute, format_album_table, show_status
from photo_offload.destinations import find_icloud_root, load_dest, resolve_dest, save_dest
from photo_offload.errors import DownloadError, UserError
from photo_offload.library import connect_library, default_library_path, load_catalog, resolve_album
from photo_offload.transfer import transfer_asset
from support import build_library, options


def _holiday(on_disk: bool = False) -> dict:
    return {
        "pk": 7,
        "title": "Holiday",
        "assets": [
            {
                "uuid": "AAAAAAAA-1111-1111-1111-111111111111",
                "filename": "IMG_0001.JPG",
                "size": 4,
                "width": 10,
                "height": 8,
                "created": 20,
                "on_disk": on_disk,
            },
            {
                "uuid": "BBBBBBBB-2222-2222-2222-222222222222",
                "filename": "clip.MOV",
                "library_filename": "BBBBBBBB-2222-2222-2222-222222222222.mov",
                "original_filename": "clip.MOV",
                "kind": 1,
                "size": 6,
                "created": 10,
                "on_disk": False,
            },
        ],
    }


class LibraryTests(unittest.TestCase):
    def test_lists_orders_and_skips_trashed_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_library(
                root,
                [
                    _holiday(),
                    {
                        "pk": 8,
                        "title": "Holiday",
                        "assets": [],
                    },
                    {
                        "pk": 3,
                        "title": "Gone",
                        "trashed": 1,
                        "assets": [
                            {
                                "uuid": "CCCCCCCC-3333-3333-3333-333333333333",
                                "filename": "gone.JPG",
                                "size": 9,
                            }
                        ],
                    },
                    {
                        "pk": 4,
                        "title": "Notes",
                        "assets": [
                            {
                                "uuid": "DDDDDDDD-4444-4444-4444-444444444444",
                                "filename": "library-name.JPG",
                                "original_filename": "",
                                "size": 3,
                                "trashed": 1,
                            },
                            {
                                "uuid": "EEEEEEEE-5555-5555-5555-555555555555",
                                "filename": "keep.JPG",
                                "original_filename": "",
                                "size": 5,
                                "link_twice": True,
                                "created": 1,
                            },
                        ],
                    },
                ],
            )
            connection = connect_library(root)
            try:
                catalog = load_catalog(connection)
            finally:
                connection.close()
            titles = [album.title for album in catalog.albums]
            self.assertEqual(titles, ["Holiday", "Holiday", "Notes"])
            holiday = next(album for album in catalog.albums if album.pk == 7)
            self.assertEqual(holiday.photo_count, 1)
            self.assertEqual(holiday.video_count, 1)
            self.assertEqual(holiday.total_bytes, 10)
            ordered = [asset.filename for asset in catalog.assets_for(7)]
            self.assertEqual(ordered, ["clip.MOV", "IMG_0001.JPG"])
            notes = catalog.assets_for(4)
            self.assertEqual(len(notes), 1)
            self.assertEqual(notes[0].filename, "keep.JPG")
            with self.assertRaises(UserError):
                resolve_album(catalog.albums, "Holiday", None)
            resolved = resolve_album(catalog.albums, "holiday", 7)
            self.assertEqual(resolved.pk, 7)
            self.assertIn("Holiday", format_album_table(catalog.albums))

    def test_live_library_schema_when_present(self):
        library = default_library_path()
        if not (library / "database" / "Photos.sqlite").is_file():
            self.skipTest("no Photos library")
        connection = connect_library(library)
        try:
            catalog = load_catalog(connection)
        finally:
            connection.close()
        self.assertGreater(len(catalog.albums), 0)
        titles = [album.title for album in catalog.albums]
        duplicates = {title for title in titles if titles.count(title) > 1}
        if duplicates:
            with self.assertRaises(UserError):
                resolve_album(catalog.albums, sorted(duplicates)[0], None)
        for album in catalog.albums:
            self.assertGreaterEqual(album.total_bytes, 0)
            ids = [asset.uuid for asset in catalog.assets_for(album.pk)]
            self.assertEqual(len(ids), len(set(ids)))


class TransferTests(unittest.TestCase):
    def test_copies_a_local_original_without_asking_icloud(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = build_library(root / "library", [_holiday(on_disk=True)])
            connection = connect_library(library)
            try:
                photo = load_catalog(connection).assets_for(7)[1]
            finally:
                connection.close()
            dest = root / "dest" / "IMG_0001.JPG"

            class Unused:
                def ensure_authorized(self):
                    raise AssertionError("local file should be copied directly")

                def download(self, *_args):
                    raise AssertionError("local file should be copied directly")

            origin = transfer_asset(photo, dest, library, Unused(), root / "stage.bin")
            self.assertEqual(origin, "local")
            self.assertEqual(dest.read_bytes(), b"xxxx")

    def test_rejects_a_short_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = build_library(root / "library", [_holiday()])
            connection = connect_library(library)
            try:
                photo = next(
                    asset
                    for asset in load_catalog(connection).assets_for(7)
                    if asset.filename == "IMG_0001.JPG"
                )
            finally:
                connection.close()

            class Short:
                def ensure_authorized(self):
                    pass

                def download(self, asset, dest, progress):
                    dest.write_bytes(b"no")

            with self.assertRaises(DownloadError):
                transfer_asset(photo, root / "out.JPG", library, Short(), root / "stage.bin")
            self.assertFalse((root / "out.JPG").exists())
            self.assertFalse((root / "stage.bin").exists())


class RunTests(unittest.TestCase):
    def _library(self, root: Path, on_disk: bool = False) -> Path:
        return build_library(root / "library", [_holiday(on_disk=on_disk)])

    def test_copies_local_and_downloaded_files_then_skips_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._library(root, on_disk=True)
            source = FakeSource()
            lines: list[str] = []
            code = execute(
                options(root, album="Holiday"),
                source_factory=lambda: source,
                sleep=lambda _seconds: None,
                write=lines.append,
            )
            self.assertEqual(code, 0)
            self.assertEqual(source.calls, 1)
            dest = root / "dest"
            self.assertEqual((dest / "IMG_0001.JPG").read_bytes(), b"xxxx")
            self.assertEqual((dest / "clip.MOV").read_bytes(), b"yyyyyy")
            again = FakeSource()
            code = execute(
                options(root, album="Holiday"),
                source_factory=lambda: again,
                sleep=lambda _seconds: None,
                write=lines.append,
            )
            self.assertEqual(code, 0)
            self.assertEqual(again.calls, 0)
            self.assertTrue(any("already in the folder" in line for line in lines))

    def test_failed_download_is_reported_and_leaves_the_folder_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._library(root, on_disk=False)
            source = FakeSource(payload=b"no")
            delays: list[int] = []
            code = execute(
                options(root, album="Holiday", photos_only=True, retries=2),
                source_factory=lambda: source,
                sleep=delays.append,
                write=lambda _line: None,
            )
            self.assertEqual(code, 1)
            self.assertEqual(source.calls, 2)
            self.assertEqual(delays, [5])
            self.assertFalse((root / "dest" / "IMG_0001.JPG").exists())

    def test_limit_copies_one_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._library(root, on_disk=False)
            source = FakeSource()
            code = execute(
                options(root, album="Holiday", limit=1),
                source_factory=lambda: source,
                sleep=lambda _seconds: None,
                write=lambda _line: None,
            )
            self.assertEqual(code, 0)
            self.assertEqual(source.calls, 1)
            present = list((root / "dest").glob("*"))
            self.assertEqual(len(present), 1)

    def test_dry_run_does_not_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._library(root)
            source = FakeSource()
            code = execute(
                options(root, album="Holiday", dry_run=True),
                source_factory=lambda: source,
                write=lambda _line: None,
            )
            self.assertEqual(code, 0)
            self.assertEqual(source.calls, 0)
            self.assertFalse((root / "dest").exists())

    def test_status_sees_a_finished_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._library(root, on_disk=True)
            execute(
                options(root, album="Holiday", photos_only=True),
                source_factory=FakeSource,
                sleep=lambda _seconds: None,
                write=lambda _line: None,
            )
            lines: list[str] = []
            code = show_status(options(root, album="Holiday", photos_only=True), write=lines.append)
            self.assertEqual(code, 0)
            self.assertTrue(any("1 of 1" in line for line in lines))


class DestinationTests(unittest.TestCase):
    def test_explicit_folder_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chosen = resolve_dest(str(root / "exact"), root / "missing.json", None, "Holiday")
            self.assertEqual(chosen, root / "exact")

    def test_saved_folder_and_icloud_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            save_dest(config, root / "saved")
            self.assertEqual(load_dest(config), root / "saved")
            self.assertEqual(
                resolve_dest(None, config, root / "icloud", "Holiday"),
                root / "saved",
            )
            self.assertEqual(
                resolve_dest(None, root / "missing.json", root / "icloud", "Holiday"),
                root / "icloud" / "Photo Offload" / "Holiday",
            )
            with self.assertRaises(UserError):
                resolve_dest(None, root / "missing.json", None, "Holiday")

    def test_finds_a_writable_icloud_root_and_skips_a_locked_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            stub = home / "Library" / "CloudStorage" / "iCloudDrive-old"
            stub.mkdir(parents=True)
            stub.chmod(0o500)
            try:
                self.assertIsNone(find_icloud_root(home))
            finally:
                stub.chmod(0o700)
            root = home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
            root.mkdir(parents=True)
            self.assertEqual(find_icloud_root(home), root)


class FakeSource:
    def __init__(self, payload: bytes | None = None):
        self.calls = 0
        self.payload = payload

    def ensure_authorized(self):
        return None

    def download(self, asset, dest, progress):
        self.calls += 1
        dest.write_bytes(self.payload if self.payload is not None else b"y" * asset.size)
        if progress is not None:
            progress(1.0, asset.size)


if __name__ == "__main__":
    unittest.main()
