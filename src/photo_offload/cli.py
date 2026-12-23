"""Command line for copying an album at original quality."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from photo_offload import __version__
from photo_offload.commands import (
    RunOptions,
    execute,
    save_config,
    show_albums,
    show_doctor,
    show_status,
)
from photo_offload.cloud_move import APP_DIR, MoveOptions, move_album
from photo_offload.errors import PhotoOffloadError
from photo_offload.library import default_library_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="photo-offload",
        description=(
            "Copy original-quality photos and videos from an album into a folder. "
            "The originals come from iCloud Photos through the Photos library on this Mac, "
            "one file at a time. A file is moved into the folder only after its size matches "
            "the original. Run the same command again after a failure; finished files are skipped."
        ),
    )
    parser.add_argument("--version", action="version", version=f"photo-offload {__version__}")
    parser.add_argument(
        "--library",
        type=Path,
        default=None,
        help="Photos library. Defaults to ~/Pictures/Photos Library.photoslibrary",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Show the library, Photos access, and iCloud Drive")
    sub.add_parser("albums", help="List albums and the size of their originals")

    config = sub.add_parser("config", help="Remember the destination folder")
    config.add_argument("--dest", required=True, help="Folder that later runs copy into")

    run = sub.add_parser("run", help="Copy one album into a folder")
    _add_album_args(run)
    run.add_argument("--dest", help="Exact folder to receive the files")
    run.add_argument("--limit", type=int, help="Copy at most this many files that are still missing")
    run.add_argument("--photos-only", action="store_true", help="Skip videos")
    run.add_argument("--retries", type=int, default=5, help="Attempts per file (default 5)")
    run.add_argument("--dry-run", action="store_true", help="Show what would be copied")
    run.add_argument(
        "--wait-upload",
        action="store_true",
        help="After copying, wait until iCloud Drive reports the files uploaded",
    )
    run.add_argument(
        "--upload-timeout",
        type=int,
        default=3600,
        help="Seconds to wait when --wait-upload is set (default 3600)",
    )
    run.add_argument(
        "--ignore-space",
        action="store_true",
        help="Start even when free space is under the 2 GB cushion",
    )

    status = sub.add_parser("status", help="Show how much of an album is in the folder")
    _add_album_args(status)
    status.add_argument("--dest", help="Exact folder to check")

    move = sub.add_parser(
        "move",
        help="Through iCloud.com: copy an album's originals to an iCloud Drive folder, then delete them from Photos",
    )
    move.add_argument("--apple-id", required=True, help="Apple ID with a saved session")
    move.add_argument("--album", required=True, help="Album name in iCloud Photos")
    move.add_argument("--folder", required=True, help="Folder at the top of iCloud Drive")
    move.add_argument("--log", type=Path, help="Progress file (default: <folder>-move.json in app support)")
    move.add_argument("--limit", type=int, help="Move at most this many photos")
    move.add_argument("--dry-run", action="store_true", help="Count what would move")
    move.add_argument("--keep", action="store_true", help="Upload but do not delete from Photos")
    move.add_argument("--retries", type=int, default=5, help="Attempts per file (default 5)")

    args = parser.parse_args(argv)
    library = args.library or default_library_path()
    try:
        if args.command == "doctor":
            return show_doctor(library)
        if args.command == "albums":
            return show_albums(library)
        if args.command == "config":
            return save_config(Path(args.dest))
        if args.command == "move":
            return move_album(_move_options(args))
        options = RunOptions(
            album=args.album,
            album_id=args.id,
            dest=args.dest,
            library=library,
            limit=getattr(args, "limit", None),
            photos_only=getattr(args, "photos_only", False),
            retries=getattr(args, "retries", 5),
            dry_run=getattr(args, "dry_run", False),
            wait_upload=getattr(args, "wait_upload", False),
            upload_timeout=getattr(args, "upload_timeout", 3600),
            ignore_space=getattr(args, "ignore_space", False),
        )
        if args.command == "status":
            return show_status(options)
        return execute(options)
    except PhotoOffloadError as exc:
        print(exc, file=sys.stderr)
        return 2


def _move_options(args: argparse.Namespace) -> MoveOptions:
    slug = args.folder.lower().replace(" ", "-")
    return MoveOptions(
        apple_id=args.apple_id,
        album=args.album,
        folder=args.folder,
        log=args.log or APP_DIR / f"{slug}-move.json",
        work_dir=APP_DIR / "move-work",
        limit=args.limit,
        dry_run=args.dry_run,
        keep=args.keep,
        retries=args.retries,
    )


def _add_album_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--album", help="Album name, as shown by the albums command")
    parser.add_argument("--id", type=int, help="Album id, for two albums with the same name")
