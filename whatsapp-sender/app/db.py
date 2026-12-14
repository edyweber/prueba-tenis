"""Persistencia en SQLite (un solo archivo, sin instalar nada)."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',      -- draft, ready, sending, paused, done
    columns_json TEXT NOT NULL,
    delimiter TEXT NOT NULL DEFAULT ',',
    phone_column TEXT,
    template_json TEXT,
    mapping_json TEXT,
    last_error TEXT,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    row_num INTEGER NOT NULL,
    data_json TEXT NOT NULL,
    phone TEXT,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending, skipped, sent, delivered, read, failed
    error TEXT,
    wamid TEXT,
    sent_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_contacts_campaign ON contacts(campaign_id, status);
CREATE INDEX IF NOT EXISTS idx_contacts_wamid ON contacts(wamid);
CREATE TABLE IF NOT EXISTS optouts (
    phone TEXT PRIMARY KEY,
    reason TEXT,
    created_at TEXT NOT NULL
);
"""

STATUS_RANK = {"pending": 0, "sent": 1, "delivered": 2, "read": 3}


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def connect():
    conn = sqlite3.connect(settings.database_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    os.makedirs(os.path.dirname(settings.database_path) or ".", exist_ok=True)
    with connect() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # Si la app se cortó en medio de un envío, la campaña queda pausada para reanudarla.
        conn.execute("UPDATE campaigns SET status='paused', last_error='El envío se interrumpió (reinicio del servidor). Podés reanudarlo.' WHERE status='sending'")


# ---------- campañas ----------

def create_campaign(name: str, columns: list[str], rows: list[dict], delimiter: str, phone_column: str | None) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO campaigns (name, created_at, columns_json, delimiter, phone_column) VALUES (?, ?, ?, ?, ?)",
            (name, now(), json.dumps(columns, ensure_ascii=False), delimiter, phone_column),
        )
        campaign_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO contacts (campaign_id, row_num, data_json) VALUES (?, ?, ?)",
            [(campaign_id, i + 2, json.dumps(row, ensure_ascii=False)) for i, row in enumerate(rows)],
        )
    return campaign_id


def _campaign_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    c = dict(row)
    c["columns"] = json.loads(c.pop("columns_json"))
    c["template"] = json.loads(c["template_json"]) if c.get("template_json") else None
    c["mapping"] = json.loads(c["mapping_json"]) if c.get("mapping_json") else {}
    return c


def get_campaign(campaign_id: int) -> dict | None:
    with connect() as conn:
        return _campaign_dict(conn.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone())


def get_status(campaign_id: int) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT status FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
        return row["status"] if row else None


def list_campaigns() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()
        result = []
        for row in rows:
            c = _campaign_dict(row)
            c["counts"] = _counts(conn, c["id"])
            result.append(c)
        return result


def update_campaign(campaign_id: int, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE campaigns SET {cols} WHERE id=?", (*fields.values(), campaign_id))


def delete_campaign(campaign_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM contacts WHERE campaign_id=?", (campaign_id,))
        conn.execute("DELETE FROM campaigns WHERE id=?", (campaign_id,))


def _counts(conn: sqlite3.Connection, campaign_id: int) -> dict:
    counts = {s: 0 for s in ("pending", "skipped", "sent", "delivered", "read", "failed")}
    for row in conn.execute("SELECT status, COUNT(*) n FROM contacts WHERE campaign_id=? GROUP BY status", (campaign_id,)):
        counts[row["status"]] = row["n"]
    counts["total"] = sum(counts.values())
    counts["valid"] = counts["total"] - counts["skipped"]
    counts["processed"] = counts["sent"] + counts["delivered"] + counts["read"] + counts["failed"]
    return counts


def campaign_counts(campaign_id: int) -> dict:
    with connect() as conn:
        return _counts(conn, campaign_id)


# ---------- contactos ----------

def _contact_dict(row: sqlite3.Row) -> dict:
    c = dict(row)
    c["data"] = json.loads(c.pop("data_json"))
    return c


def all_contacts(campaign_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM contacts WHERE campaign_id=? ORDER BY id", (campaign_id,)).fetchall()
        return [_contact_dict(r) for r in rows]


def list_contacts(campaign_id: int, status: str | None = None, limit: int = 200, offset: int = 0) -> list[dict]:
    sql = "SELECT * FROM contacts WHERE campaign_id=?"
    params: list = [campaign_id]
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY id LIMIT ? OFFSET ?"
    params += [limit, offset]
    with connect() as conn:
        return [_contact_dict(r) for r in conn.execute(sql, params).fetchall()]


def pending_contacts(campaign_id: int, limit: int = 50) -> list[dict]:
    return list_contacts(campaign_id, "pending", limit)


def save_prepared_contacts(updates: list[tuple]) -> None:
    """updates: (phone, status, error, contact_id)"""
    with connect() as conn:
        conn.executemany("UPDATE contacts SET phone=?, status=?, error=?, wamid=NULL, sent_at=NULL, updated_at=NULL WHERE id=?", updates)


def mark_sent(contact_id: int, wamid: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE contacts SET status='sent', wamid=?, error=NULL, sent_at=?, updated_at=? WHERE id=?",
                     (wamid, now(), now(), contact_id))


def mark_failed(contact_id: int, error: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE contacts SET status='failed', error=?, updated_at=? WHERE id=?", (error, now(), contact_id))


def retry_failed(campaign_id: int) -> int:
    with connect() as conn:
        cur = conn.execute("UPDATE contacts SET status='pending', error=NULL, wamid=NULL WHERE campaign_id=? AND status='failed'",
                           (campaign_id,))
        return cur.rowcount


def apply_status_update(wamid: str, status: str, error: str | None = None) -> bool:
    """Actualiza el estado según el webhook. Los estados solo avanzan (sent -> delivered -> read)."""
    with connect() as conn:
        row = conn.execute("SELECT id, status FROM contacts WHERE wamid=?", (wamid,)).fetchone()
        if row is None:
            return False
        if status == "failed":
            conn.execute("UPDATE contacts SET status='failed', error=?, updated_at=? WHERE id=?",
                         (error or "Falló la entrega", now(), row["id"]))
        elif status in STATUS_RANK and row["status"] != "failed" and STATUS_RANK[status] > STATUS_RANK.get(row["status"], 0):
            conn.execute("UPDATE contacts SET status=?, updated_at=? WHERE id=?", (status, now(), row["id"]))
        return True


# ---------- bajas (opt-out) ----------

def add_optout(phone: str, reason: str = "") -> None:
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO optouts (phone, reason, created_at) VALUES (?, ?, ?)", (phone, reason, now()))


def remove_optout(phone: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM optouts WHERE phone=?", (phone,))


def list_optouts() -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM optouts ORDER BY created_at DESC").fetchall()]


def optout_set() -> set[str]:
    with connect() as conn:
        return {r["phone"] for r in conn.execute("SELECT phone FROM optouts")}
