"""Build a tiny Photos-library stand-in for tests."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from photo_offload.commands import RunOptions

SCHEMA = """
CREATE TABLE ZGENERICALBUM (
    Z_PK INTEGER PRIMARY KEY,
    Z_ENT INTEGER,
    ZKIND INTEGER,
    ZTITLE TEXT,
    ZTRASHEDSTATE INTEGER
);
CREATE TABLE ZASSET (
    Z_PK INTEGER PRIMARY KEY,
    ZUUID TEXT,
    ZKIND INTEGER,
    ZFILENAME TEXT,
    ZDATECREATED REAL,
    ZTRASHEDSTATE INTEGER
);
CREATE TABLE ZADDITIONALASSETATTRIBUTES (
    ZASSET INTEGER,
    ZORIGINALFILENAME TEXT,
    ZORIGINALFILESIZE INTEGER,
    ZORIGINALWIDTH INTEGER,
    ZORIGINALHEIGHT INTEGER
);
CREATE TABLE Z_33ASSETS (
    Z_33ALBUMS INTEGER,
    Z_3ASSETS INTEGER
);
"""


def build_library(root: Path, albums: list[dict]) -> Path:
    database = root / "database"
    database.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database / "Photos.sqlite")
    connection.executescript(SCHEMA)
    asset_pk = 1
    for album in albums:
        connection.execute(
            "INSERT INTO ZGENERICALBUM VALUES (?, 33, 2, ?, ?)",
            (album["pk"], album["title"], album.get("trashed", 0)),
        )
        for asset in album.get("assets", []):
            connection.execute(
                "INSERT INTO ZASSET VALUES (?, ?, ?, ?, ?, ?)",
                (
                    asset_pk,
                    asset["uuid"],
                    asset.get("kind", 0),
                    asset.get("library_filename", asset["filename"]),
                    asset.get("created", 0),
                    asset.get("trashed", 0),
                ),
            )
            connection.execute(
                "INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (?, ?, ?, ?, ?)",
                (
                    asset_pk,
                    asset.get("original_filename", asset["filename"]),
                    asset.get("size", 0),
                    asset.get("width", 0),
                    asset.get("height", 0),
                ),
            )
            links = 2 if asset.get("link_twice") else 1
            for _ in range(links):
                connection.execute(
                    "INSERT INTO Z_33ASSETS VALUES (?, ?)",
                    (album["pk"], asset_pk),
                )
            if asset.get("on_disk"):
                folder = root / "originals" / asset["uuid"][0]
                folder.mkdir(parents=True, exist_ok=True)
                name = asset.get("library_filename", asset["filename"])
                (folder / name).write_bytes(b"x" * asset["size"])
            asset_pk += 1
    connection.commit()
    connection.close()
    return root


def options(tmp: Path, **kwargs) -> RunOptions:
    base = dict(
        library=tmp / "library",
        dest=str(tmp / "dest"),
        state_path=tmp / "state.sqlite",
        log_path=tmp / "run.log",
        staging_path=tmp / "staging",
        lock_path=tmp / "run.lock",
        config_file=tmp / "config.json",
        keep_awake=False,
    )
    base.update(kwargs)
    return RunOptions(**base)
