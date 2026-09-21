"""Read album membership and original sizes from the Photos library database."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from photo_offload.errors import UserError

_ALBUMS = """
SELECT Z_PK, ZTITLE
FROM ZGENERICALBUM
WHERE Z_ENT = 33
  AND ZKIND = 2
  AND COALESCE(ZTRASHEDSTATE, 0) = 0
  AND ZTITLE IS NOT NULL
  AND ZTITLE != ''
"""

_ASSETS = """
SELECT
    g.Z_PK AS album_pk,
    a.ZUUID AS uuid,
    a.ZKIND AS kind,
    a.ZFILENAME AS library_filename,
    a.ZDATECREATED AS created,
    COALESCE(NULLIF(aa.ZORIGINALFILENAME, ''), a.ZFILENAME) AS filename,
    COALESCE(aa.ZORIGINALFILESIZE, 0) AS size,
    COALESCE(aa.ZORIGINALWIDTH, 0) AS width,
    COALESCE(aa.ZORIGINALHEIGHT, 0) AS height
FROM ZGENERICALBUM g
JOIN Z_33ASSETS j ON j.Z_33ALBUMS = g.Z_PK
JOIN ZASSET a ON a.Z_PK = j.Z_3ASSETS
LEFT JOIN ZADDITIONALASSETATTRIBUTES aa ON aa.ZASSET = a.Z_PK
WHERE g.Z_ENT = 33
  AND g.ZKIND = 2
  AND COALESCE(g.ZTRASHEDSTATE, 0) = 0
  AND COALESCE(a.ZTRASHEDSTATE, 0) = 0
  AND a.ZUUID IS NOT NULL
  AND a.ZUUID != ''
"""


@dataclass(frozen=True)
class Asset:
    uuid: str
    kind: str
    filename: str
    library_filename: str
    size: int
    width: int
    height: int
    created: float | None


@dataclass(frozen=True)
class Album:
    pk: int
    title: str
    photo_count: int
    video_count: int
    other_count: int
    total_bytes: int

    @property
    def item_count(self) -> int:
        return self.photo_count + self.video_count + self.other_count


@dataclass(frozen=True)
class Catalog:
    albums: list[Album]
    _assets: dict[int, list[Asset]]

    def assets_for(self, pk: int) -> list[Asset]:
        return list(self._assets.get(pk, []))


def default_library_path() -> Path:
    override = os.environ.get("PHOTO_OFFLOAD_LIBRARY")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Pictures" / "Photos Library.photoslibrary"


def connect_library(library: Path) -> sqlite3.Connection:
    database = library / "database" / "Photos.sqlite"
    if not database.is_file():
        raise UserError(f"Photos database not found at {database}.")
    uri = database.resolve().as_uri() + "?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=30)
    except sqlite3.Error as exc:
        raise UserError(f"Could not read the Photos database: {exc}") from exc
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def load_catalog(connection: sqlite3.Connection) -> Catalog:
    titles = {
        int(row["Z_PK"]): str(row["ZTITLE"])
        for row in connection.execute(_ALBUMS)
    }
    grouped: dict[int, list[Asset]] = {pk: [] for pk in titles}
    for row in connection.execute(_ASSETS):
        album_pk = int(row["album_pk"])
        if album_pk not in grouped:
            continue
        grouped[album_pk].append(_asset_from_row(row))
    assets = {pk: _dedupe(items) for pk, items in grouped.items()}
    albums = [
        _album(pk, title, assets[pk])
        for pk, title in titles.items()
    ]
    albums.sort(key=lambda album: (album.title.casefold(), album.pk))
    return Catalog(albums, assets)


def resolve_album(albums: list[Album], title: str | None, album_id: int | None) -> Album:
    if album_id is not None:
        for album in albums:
            if album.pk == album_id:
                return album
        raise UserError(f"No album with id {album_id}.")
    if not title:
        raise UserError("Pass an album name.")
    exact = [album for album in albums if album.title == title]
    chosen = exact or [
        album for album in albums if album.title.casefold() == title.casefold()
    ]
    if not chosen:
        raise UserError(f"No album named {title!r}. Run the albums command to see names.")
    if len(chosen) > 1:
        lines = "\n".join(
            f"  --id {album.pk}  {album.title}  ({album.photo_count} photos, {album.video_count} videos)"
            for album in chosen
        )
        raise UserError(f"More than one album is named {title!r}. Pick one:\n{lines}")
    return chosen[0]


def local_original(library: Path, asset: Asset) -> Path | None:
    """Return the original already stored in the library when its size matches."""
    if not asset.uuid or not asset.library_filename or asset.size <= 0:
        return None
    root = (library / "originals").resolve()
    path = (root / asset.uuid[0] / asset.library_filename).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    if path.is_file() and path.stat().st_size == asset.size:
        return path
    return None


def count_local_originals(library: Path) -> int:
    root = library / "originals"
    if not root.is_dir():
        return 0
    total = 0
    for _dirpath, _dirnames, filenames in os.walk(root):
        total += sum(1 for name in filenames if not name.startswith("."))
    return total


def _asset_from_row(row: sqlite3.Row) -> Asset:
    created = row["created"]
    return Asset(
        uuid=str(row["uuid"]),
        kind=_kind_name(int(row["kind"] or 0)),
        filename=str(row["filename"] or row["library_filename"] or row["uuid"]),
        library_filename=str(row["library_filename"] or ""),
        size=int(row["size"] or 0),
        width=int(row["width"] or 0),
        height=int(row["height"] or 0),
        created=float(created) if created is not None else None,
    )


def _kind_name(kind: int) -> str:
    if kind == 1:
        return "video"
    if kind == 0:
        return "photo"
    return "other"


def _dedupe(assets: list[Asset]) -> list[Asset]:
    best: dict[str, Asset] = {}
    for asset in assets:
        previous = best.get(asset.uuid)
        if previous is None or asset.size > previous.size:
            best[asset.uuid] = asset
    return sorted(best.values(), key=lambda asset: (asset.created or 0, asset.uuid))


def _album(pk: int, title: str, assets: list[Asset]) -> Album:
    return Album(
        pk=pk,
        title=title,
        photo_count=sum(1 for asset in assets if asset.kind == "photo"),
        video_count=sum(1 for asset in assets if asset.kind == "video"),
        other_count=sum(1 for asset in assets if asset.kind == "other"),
        total_bytes=sum(asset.size for asset in assets),
    )
