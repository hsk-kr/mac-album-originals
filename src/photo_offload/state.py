"""Remember which originals have already been placed in a folder."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._con = sqlite3.connect(path)
        self._con.execute(
            """
            CREATE TABLE IF NOT EXISTS exported (
                uuid TEXT NOT NULL,
                dest_dir TEXT NOT NULL,
                file_name TEXT NOT NULL,
                bytes INTEGER NOT NULL,
                finished_at TEXT NOT NULL,
                PRIMARY KEY (uuid, dest_dir)
            )
            """
        )
        self._con.commit()

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> "State":
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def names_for(self, dest_dir: Path) -> dict[str, str]:
        rows = self._con.execute(
            "SELECT uuid, file_name FROM exported WHERE dest_dir = ?",
            (str(dest_dir),),
        )
        return {uuid: name for uuid, name in rows}

    def record(self, uuid: str, dest_dir: Path, file_name: str, size: int) -> None:
        finished = datetime.now(timezone.utc).isoformat()
        self._con.execute(
            """
            INSERT INTO exported (uuid, dest_dir, file_name, bytes, finished_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(uuid, dest_dir) DO UPDATE SET
                file_name = excluded.file_name,
                bytes = excluded.bytes,
                finished_at = excluded.finished_at
            """,
            (uuid, str(dest_dir), file_name, size, finished),
        )
        self._con.commit()
