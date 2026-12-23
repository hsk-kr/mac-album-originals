"""Move an iCloud Photos album into an iCloud Drive folder through iCloud.com.

Each original is downloaded at full quality and its byte count checked, then uploaded
to the Drive folder. Only after the folder listing shows every part with the right size
is the photo deleted from iCloud Photos (it goes to Recently Deleted for 30 days).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
from photo_offload.errors import DownloadError, UserError
from photo_offload.retry import run_attempts
from photo_offload.text import fmt_bytes

APP_DIR = Path.home() / "Library" / "Application Support" / "photo-offload"
SESSION_DIR = APP_DIR / "icloud-session"
CHUNK = 1024 * 1024
TIMEOUT_SECONDS = 300
BATCH = 20
LINK_MAX_AGE = 10 * 60
MAX_ROUNDS = 3
EXPIRED = 410


@dataclass(frozen=True)
class MoveOptions:
    apple_id: str
    album: str
    folder: str
    log: Path
    work_dir: Path
    limit: int | None = None
    dry_run: bool = False
    keep: bool = False
    retries: int = 5


def login(apple_id: str) -> Any:
    from pyicloud import PyiCloudService

    # The saved session token is enough; the password is only used if it has expired.
    api = PyiCloudService(apple_id, password="", cookie_directory=str(SESSION_DIR))
    if api.requires_2fa or api.requires_2sa:
        raise UserError(f"iCloud login for {apple_id} needs a fresh sign-in and 2FA code.")
    return api


def move_album(options: MoveOptions) -> int:
    api = login(options.apple_id)
    folder = api.drive.root[options.folder]
    records = load_records(options.log)
    photos, pending = _pending(api, options, records, frozenset())
    total = sum(p.size or 0 for p in pending)
    print(f"{options.album}: {len(photos)} in album, {len(pending)} to move ({fmt_bytes(total)})")
    if options.dry_run or not pending:
        return 0
    options.work_dir.mkdir(parents=True, exist_ok=True)
    taken = set(folder.dir())
    attempts: dict[str, int] = {}
    moved = 0
    while pending:
        # Download links expire, so re-read the album once they are LINK_MAX_AGE old.
        listed_at = time.monotonic()
        for start in range(0, len(pending), BATCH):
            if time.monotonic() - listed_at > LINK_MAX_AGE:
                break
            batch = pending[start : start + BATCH]
            records, taken, batch_failed = _move_batch(api, folder, batch, records, taken, options)
            attempts = {**attempts, **{i: attempts.get(i, 0) + 1 for i in batch_failed}}
            moved += len(batch) - len(batch_failed)
            print(f"progress: moved {moved}, failing {len(batch_failed)} in this batch", flush=True)
        if options.limit is not None and moved >= options.limit:
            break
        # A photo that failed gets fresh links next round, up to MAX_ROUNDS tries.
        gave_up = frozenset(i for i, n in attempts.items() if n >= MAX_ROUNDS)
        _, pending = _pending(api, options, records, gave_up)
    gave_up = sorted(i for i, n in attempts.items() if n >= MAX_ROUNDS)
    for asset_id in gave_up:
        print(f"not moved: {asset_id}")
    print(f"done: moved {moved}, not moved {len(gave_up)}", flush=True)
    return 1 if gave_up else 0


def _pending(api, options: MoveOptions, records, skip: frozenset[str]):
    photos = _with_retries(lambda: list(api.photos.albums[options.album]), "read album", options)
    finished = {k for k, r in records.items() if r.deleted or (options.keep and r.uploaded)}
    pending = [p for p in photos if p.id not in skip and p.id not in finished]
    if options.limit is not None:
        pending = pending[: options.limit]
    return photos, pending


def _move_batch(api, folder, batch, records, taken, options):
    failed: set[str] = set()
    for photo in batch:
        try:
            records, taken = _upload_photo(api, folder, photo, records, taken, options)
        except (DownloadError, ValueError) as exc:
            failed.add(photo.id)
            print(f"  skip {photo.filename}: {exc}", flush=True)
    listing = _with_retries(
        lambda: {child.name: child.size for child in folder.get_children(force=True)}, "list Drive folder", options
    )
    for photo in batch:
        record = records.get(photo.id)
        if record is None or not record.uploaded or record.deleted:
            continue
        if not all_present(record.files, _expected_sizes(photo), listing):
            failed.add(photo.id)
            print(f"  not deleting {photo.filename}: Drive does not show every part yet", flush=True)
            continue
        if not options.keep:
            _with_retries(photo.delete, f"delete {photo.filename}", options)
            records = with_record(records, photo.id, _replace(record, deleted=True))
            save_records(options.log, records)
    return records, taken, frozenset(failed)


def _upload_photo(api, folder, photo, records, taken, options):
    existing = records.get(photo.id)
    if existing is not None and existing.uploaded:
        return records, taken
    parts = parts_for(photo.filename, photo.versions)
    names = assign_names(parts, photo.id, taken)
    for part, name in zip(parts, names):
        path = options.work_dir / name
        run_attempts(
            lambda: _download(api, photo, part, path),
            options.retries,
            time.sleep,
            lambda attempt, retries, delay, exc: print(f"  retry {name} in {delay}s: {exc}", flush=True),
        )
        try:
            run_attempts(
                lambda: _upload(folder, path),
                options.retries,
                time.sleep,
                lambda attempt, retries, delay, exc: print(f"  retry {name} in {delay}s: {exc}", flush=True),
            )
        finally:
            path.unlink(missing_ok=True)
        print(f"  uploaded {name} ({fmt_bytes(part.size)})", flush=True)
    record = MoveRecord(uploaded=True, deleted=False, name=names[0], size=parts[0].size, files=names)
    records = with_record(records, photo.id, record)
    save_records(options.log, records)
    return records, taken | set(names)


def _with_retries(action, label: str, options: MoveOptions):
    """Run a network call, retrying through dropped connections."""
    result: list = []

    def attempt() -> None:
        try:
            result.append(action())
        except Exception as exc:
            raise DownloadError(f"{label} failed: {exc}") from exc

    run_attempts(
        attempt,
        options.retries,
        time.sleep,
        lambda n, retries, delay, exc: print(f"  retry {label} in {delay}s: {exc}", flush=True),
    )
    return result[0]


def _upload(folder, path: Path) -> None:
    try:
        with path.open("rb") as handle:
            folder.upload(handle)
    except Exception as exc:
        raise DownloadError(f"upload failed: {exc}") from exc


def _download(api, photo, part: PartSpec, path: Path) -> None:
    url = photo.download_url(part.kind)
    if url is None:
        raise DownloadError(f"{part.kind} has no download link", retryable=False)
    written = 0
    try:
        with api.session.get(url, stream=True, timeout=TIMEOUT_SECONDS) as response:
            response.raise_for_status()
            with path.open("wb") as out:
                for chunk in response.iter_content(CHUNK):
                    out.write(chunk)
                    written += len(chunk)
    except Exception as exc:
        expired = f"({EXPIRED})" in str(exc) or getattr(getattr(exc, "response", None), "status_code", None) == EXPIRED
        raise DownloadError(f"download failed: {exc}", retryable=not expired) from exc
    if written != part.size:
        path.unlink(missing_ok=True)
        raise DownloadError(f"got {written} bytes, original is {part.size}")


def _expected_sizes(photo) -> tuple[int, ...]:
    return tuple(p.size for p in parts_for(photo.filename, photo.versions))


def _replace(record: MoveRecord, *, deleted: bool) -> MoveRecord:
    return MoveRecord(record.uploaded, deleted, record.name, record.size, record.files)
