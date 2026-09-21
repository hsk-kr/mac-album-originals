"""Album listing, doctor, and the copy run."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from photo_offload.destinations import (
    app_support,
    config_path,
    find_icloud_root,
    load_dest,
    resolve_dest,
    save_dest,
)
from photo_offload.errors import DownloadError, PhotoOffloadError, UserError
from photo_offload.files import (
    assert_dest_outside_library,
    clean_partials,
    clean_staging,
    exclusive_lock,
)
from photo_offload.icloud import path_icloud_state
from photo_offload.library import (
    Album,
    Asset,
    Catalog,
    connect_library,
    count_local_originals,
    default_library_path,
    load_catalog,
    resolve_album,
)
from photo_offload.photokit import authorization_label
from photo_offload.planning import (
    bytes_to_fetch,
    plan_transfers,
    space_shortfall,
    status_counts,
)
from photo_offload.retry import run_attempts
from photo_offload.state import State
from photo_offload.text import fmt_bytes
from photo_offload.transfer import transfer_asset

Write = Callable[[str], None]


@dataclass
class RunOptions:
    album: str | None = None
    album_id: int | None = None
    dest: str | None = None
    library: Path | None = None
    limit: int | None = None
    photos_only: bool = False
    retries: int = 5
    dry_run: bool = False
    wait_upload: bool = False
    upload_timeout: int = 3600
    ignore_space: bool = False
    keep_awake: bool = True
    state_path: Path | None = None
    log_path: Path | None = None
    staging_path: Path | None = None
    lock_path: Path | None = None
    config_file: Path | None = None


def format_album_table(albums: list[Album]) -> str:
    if not albums:
        return "No user albums in this library."
    headers = ("ID", "Album", "Photos", "Videos", "Other", "Original size")
    rows = [
        (
            str(album.pk),
            album.title,
            str(album.photo_count),
            str(album.video_count),
            str(album.other_count),
            fmt_bytes(album.total_bytes),
        )
        for album in albums
    ]
    totals = (
        "",
        f"{len(albums)} albums",
        str(sum(album.photo_count for album in albums)),
        str(sum(album.video_count for album in albums)),
        str(sum(album.other_count for album in albums)),
        fmt_bytes(sum(album.total_bytes for album in albums)),
    )
    widths = [len(cell) for cell in headers]
    for row in rows + [totals]:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    right = {0, 2, 3, 4, 5}

    def line(cells: tuple[str, ...]) -> str:
        parts = []
        for index, cell in enumerate(cells):
            parts.append(cell.rjust(widths[index]) if index in right else cell.ljust(widths[index]))
        return "  ".join(parts)

    body = [line(headers), line(tuple("-" * width for width in widths))]
    body.extend(line(row) for row in rows)
    body.append(line(tuple("-" * width for width in widths)))
    body.append(line(totals))
    return "\n".join(body)


def doctor_text(
    library: Path,
    *,
    album_count: int,
    item_count: int,
    original_bytes: int,
    local_files: int,
    icloud_root: Path | None,
    access: str,
) -> str:
    lines = [
        f"Photos library: {library}",
        f"Albums: {album_count}",
        f"Photos and videos in those albums: {item_count} ({fmt_bytes(original_bytes)} of originals)",
        f"Original files already stored on this Mac: {local_files}",
        f"Photos access: {access}",
    ]
    if icloud_root is None:
        lines.append(
            "iCloud Drive: turned off on this Mac. "
            "Turn it on in System Settings → Apple Account → iCloud → iCloud Drive. "
            "Keep iCloud Drive off on the iPhone so the full-size files stay off the phone."
        )
    else:
        lines.append(f"iCloud Drive: {icloud_root}")
    return "\n".join(lines)


def show_albums(library: Path, write: Write = print) -> int:
    catalog = _catalog(library)
    write(format_album_table(catalog.albums))
    return 0


def show_doctor(library: Path, write: Write = print) -> int:
    if not library.exists():
        raise UserError(f"Photos library not found at {library}.")
    catalog = _catalog(library)
    assets = [asset for album in catalog.albums for asset in catalog.assets_for(album.pk)]
    # The same photo can sit in more than one album. Count library originals separately.
    write(
        doctor_text(
            library,
            album_count=len(catalog.albums),
            item_count=len({asset.uuid for asset in assets}),
            original_bytes=sum(
                asset.size
                for asset in {asset.uuid: asset for asset in assets}.values()
            ),
            local_files=count_local_originals(library),
            icloud_root=find_icloud_root(),
            access=authorization_label(),
        )
    )
    return 0


def show_status(options: RunOptions, write: Write = print) -> int:
    library = _library(options)
    catalog = _catalog(library)
    album, assets = _selected(catalog, options)
    if options.photos_only:
        assets = [asset for asset in assets if asset.kind == "photo"]
    dest = _destination(options, album.title)
    with State(_state_path(options)) as state:
        plans = plan_transfers(assets, dest, state.names_for(dest))
    counts = status_counts(plans, dest, path_icloud_state)
    write(
        "\n".join(
            [
                f"{album.title}: {counts['present']} of {counts['total']} originals are in {dest}",
                f"Still to copy: {counts['missing']}",
                f"iCloud upload finished: {counts['uploaded']}",
                f"Uploading: {counts['uploading']}",
                f"Waiting to upload: {counts['pending']}",
                f"On this Mac only: {counts['local']}",
            ]
        )
    )
    if counts["missing"]:
        write("Run the same copy command again. Finished files are skipped.")
    return 0


def save_config(dest: Path, path: Path | None = None, write: Write = print) -> int:
    target = (path or config_path()).expanduser()
    folder = dest.expanduser().resolve()
    save_dest(target, folder)
    write(f"Saved the folder {folder}")
    return 0


def execute(
    options: RunOptions,
    *,
    source_factory: Callable | None = None,
    sleep=time.sleep,
    write: Write = print,
) -> int:
    if options.retries < 1:
        raise UserError("Retries has to be at least 1.")
    if options.limit is not None and options.limit < 0:
        raise UserError("Limit has to be zero or more.")
    library = _library(options)
    catalog = _catalog(library)
    album, assets = _selected(catalog, options)
    if options.photos_only:
        assets = [asset for asset in assets if asset.kind == "photo"]
    dest = _destination(options, album.title).resolve()
    assert_dest_outside_library(dest, library)
    write(
        f"{album.title}: {len(assets)} items, "
        f"{fmt_bytes(sum(asset.size for asset in assets))} of originals"
    )
    if not assets:
        write("That album has no photos." if options.photos_only else "That album is empty.")
        return 0

    with State(_state_path(options)) as state:
        plans = plan_transfers(assets, dest, state.names_for(dest))
        by_id = {asset.uuid: asset for asset in assets}
        needed = bytes_to_fetch(assets, plans)
        fetches = sum(1 for plan in plans if plan.action == "fetch")
        skips = len(plans) - fetches
        write(f"Already in the folder: {skips}. Still to copy: {fetches} ({fmt_bytes(needed)}).")
        if options.dry_run:
            _print_plan(plans, by_id, options.limit, write)
            write(f"Folder: {dest}")
            return 0

        usage_root = dest if dest.exists() else dest.parent
        if not usage_root.exists():
            usage_root = Path.home()
        free = shutil.disk_usage(usage_root).free
        short = space_shortfall(needed, free)
        if short and not options.ignore_space:
            raise UserError(
                f"This copy needs {fmt_bytes(needed)} plus a 2 GB cushion, "
                f"and {fmt_bytes(free)} is free. "
                "Free some space or pass --ignore-space."
            )

        if fetches == 0:
            for plan in plans:
                asset = by_id[plan.uuid]
                if plan.record_existing:
                    state.record(plan.uuid, dest, plan.dest_name, asset.size)
            write(f"Folder: {dest}")
            _write_folder_hint(dest, write)
            return 0

        staging = _staging_path(options)
        staging.mkdir(parents=True, exist_ok=True)
        dest.mkdir(parents=True, exist_ok=True)
        clean_partials(dest)
        clean_staging(staging)
        saved = 0
        failed: list[tuple[Asset, str]] = []
        started = 0
        source = None
        log_path = _log_path(options)

        def factory():
            if source_factory is not None:
                return source_factory()
            from photo_offload.photokit import PhotoKitSource

            return PhotoKitSource()

        with exclusive_lock(_lock_path(options)), keep_awake(options.keep_awake):
            total = len(plans)
            for index, plan in enumerate(plans, start=1):
                asset = by_id[plan.uuid]
                prefix = f"[{index}/{total}] {plan.dest_name}"
                if plan.action == "skip":
                    if plan.record_existing:
                        state.record(plan.uuid, dest, plan.dest_name, asset.size)
                    write(f"{prefix} already in the folder")
                    continue
                if options.limit is not None and started >= options.limit:
                    continue
                started += 1

                pulse = {"at": 0.0, "pct": -1}

                def progress(fraction: float | None, nbytes: int, *, label=prefix) -> None:
                    if nbytes <= 0:
                        return
                    now = time.monotonic()
                    pct = None if fraction is None else int(fraction * 100)
                    if now - pulse["at"] < 2 and pct != 100:
                        return
                    pulse["at"] = now
                    pulse["pct"] = -1 if pct is None else pct
                    if pct is None:
                        message = f"{label}  {fmt_bytes(nbytes)}"
                    else:
                        message = f"{label}  {pct:3d}%  {fmt_bytes(nbytes)}"
                    write(message)

                def once(asset=asset, plan=plan) -> None:
                    nonlocal source
                    local_first = True
                    from photo_offload.library import local_original

                    if local_original(library, asset) is None:
                        local_first = False
                        if source is None:
                            source = factory()
                            source.ensure_authorized()
                    transfer_asset(
                        asset,
                        dest / plan.dest_name,
                        library,
                        source,
                        staging / f"{asset.uuid}.bin",
                        progress if not local_first else None,
                    )

                try:
                    run_attempts(
                        once,
                        options.retries,
                        sleep,
                        lambda attempt, retries, delay, exc, label=prefix: write(
                            f"{label} retry {attempt}/{retries} in {delay}s: {exc}"
                        ),
                    )
                except DownloadError as exc:
                    failed.append((asset, str(exc)))
                    write(f"{prefix} failed: {exc}")
                    _log(log_path, f"FAIL {asset.uuid} {asset.filename} {exc}")
                    continue
                state.record(plan.uuid, dest, plan.dest_name, asset.size)
                saved += 1
                write(f"{prefix} saved {fmt_bytes(asset.size)}")
                _log(log_path, f"OK {asset.uuid} {plan.dest_name} {asset.size}")

    write(
        f"Saved {saved} original{'s' if saved != 1 else ''}, "
        f"{skips} already in the folder, "
        f"{len(failed)} failed."
    )
    if options.limit is not None and started < fetches:
        write(f"Stopped after {options.limit} copies. Run the command again for the rest.")
    write(f"Folder: {dest}")
    _write_folder_hint(dest, write)
    if failed:
        write("Run the same command again. Finished files are skipped.")
        return 1
    if options.wait_upload:
        return _wait_for_upload(dest, plans, options.upload_timeout, sleep, write)
    return 0


def _print_plan(plans, by_id, limit: int | None, write: Write) -> None:
    shown = 0
    hidden = 0
    for plan in plans:
        if plan.action == "skip":
            continue
        if limit is not None and shown >= limit:
            hidden += 1
            continue
        asset = by_id[plan.uuid]
        write(f"  {plan.dest_name}  {fmt_bytes(asset.size)}  {plan.reason}")
        shown += 1
    if hidden:
        write(f"  {hidden} more")


def _wait_for_upload(dest: Path, plans, timeout: int, sleep, write: Write) -> int:
    folder_state = path_icloud_state(dest)
    if folder_state == "local":
        write("This folder is on this Mac. iCloud Drive upload has nothing to wait for.")
        return 0
    if folder_state == "unknown":
        write("Upload state is unavailable from here.")
        return 0
    deadline = time.monotonic() + timeout
    pending = [
        dest / plan.dest_name
        for plan in plans
        if plan.action == "skip" or (dest / plan.dest_name).is_file()
    ]
    while True:
        states = [path_icloud_state(path) for path in pending if path.is_file()]
        uploaded = sum(1 for state in states if state == "uploaded")
        write(f"Uploaded {uploaded} of {len(states)}")
        if states and uploaded == len(states):
            write("iCloud Drive has finished uploading these files.")
            return 0
        if time.monotonic() >= deadline:
            write("Still uploading. Run status later to see the rest.")
            return 1
        sleep(5)


def _write_folder_hint(dest: Path, write: Write) -> None:
    state = path_icloud_state(dest if dest.exists() else dest.parent)
    if state == "local":
        write(
            "This folder is on this Mac. "
            "To put the files in iCloud, turn on iCloud Drive and pass that folder as --dest. "
            "Files already saved are skipped on the next run."
        )
        return
    if state == "unknown":
        return
    write(
        "This folder is in iCloud Drive. macOS uploads the files from here. "
        "status shows when each file has finished uploading."
    )


def _selected(catalog: Catalog, options: RunOptions) -> tuple[Album, list[Asset]]:
    album = resolve_album(catalog.albums, options.album, options.album_id)
    return album, catalog.assets_for(album.pk)


def _destination(options: RunOptions, album_title: str) -> Path:
    return resolve_dest(
        options.dest,
        options.config_file or config_path(),
        find_icloud_root(),
        album_title,
    )


def _library(options: RunOptions) -> Path:
    return (options.library or default_library_path()).expanduser()


def _catalog(library: Path) -> Catalog:
    connection = connect_library(library)
    try:
        return load_catalog(connection)
    finally:
        connection.close()


def _state_path(options: RunOptions) -> Path:
    return options.state_path or (app_support() / "state.sqlite")


def _log_path(options: RunOptions) -> Path:
    return options.log_path or (app_support() / "photo-offload.log")


def _staging_path(options: RunOptions) -> Path:
    return options.staging_path or (app_support() / "staging")


def _lock_path(options: RunOptions) -> Path:
    return options.lock_path or (app_support() / "run.lock")


def _log(path: Path, message: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat()
    with path.open("a") as handle:
        handle.write(f"{stamp} {message}\n")


@contextmanager
def keep_awake(enabled: bool):
    if not enabled:
        yield
        return
    try:
        process = subprocess.Popen(
            ["caffeinate", "-ims", "-w", str(os.getpid())],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        yield
        return
    try:
        yield
    finally:
        if process.poll() is None:
            process.terminate()
