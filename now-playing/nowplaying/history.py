"""Historial de temas escuchados (SQLite)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path


class History:
    def __init__(self, path: str):
        p = Path(path).expanduser()
        if str(path) != ":memory:":
            p.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(p) if str(path) != ":memory:" else ":memory:")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS plays (id INTEGER PRIMARY KEY, ts REAL, key TEXT, title TEXT, artist TEXT, album TEXT, data TEXT)"
        )
        self.db.commit()

    def add(self, track: dict) -> None:
        last = self.recent(1)
        if last and last[0]["key"] == track["key"] and time.time() - last[0]["ts"] < 600:
            return  # mismo tema re-identificado, no duplicar
        self.db.execute(
            "INSERT INTO plays (ts, key, title, artist, album, data) VALUES (?,?,?,?,?,?)",
            (time.time(), track["key"], track["title"], track["artist"], track.get("album"), json.dumps(track)),
        )
        self.db.commit()

    def recent(self, n: int = 20) -> list[dict]:
        rows = self.db.execute("SELECT ts, data FROM plays ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        out = []
        for ts, data in rows:
            d = json.loads(data)
            d["ts"] = ts
            out.append(d)
        return out
