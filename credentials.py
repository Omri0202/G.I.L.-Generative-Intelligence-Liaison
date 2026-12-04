"""
credentials.py — Project G.I.L.
Secure credential vault using Windows Credential Manager (via keyring).
Passwords never touch disk in plaintext.
"""

import sqlite3
import keyring
from pathlib import Path

from gilplat import db_dir as _gil_db_dir

DB_PATH    = _gil_db_dir() / "gil.db"
KEYRING_NS = "GIL_VAULT"


# ── Database setup ────────────────────────────────────────────────────────────

def initialize_credentials() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS credentials (
                service  TEXT PRIMARY KEY,
                username TEXT NOT NULL
            )
        """)
        conn.commit()


# ── Public API ────────────────────────────────────────────────────────────────

def save_credential(service: str, username: str, password: str) -> None:
    """Store a credential. Password goes to Windows Credential Manager."""
    service = service.lower().strip()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            INSERT INTO credentials (service, username) VALUES (?, ?)
            ON CONFLICT(service) DO UPDATE SET username = excluded.username
        """, (service, username))
        conn.commit()
    keyring.set_password(KEYRING_NS, service, f"{username}||{password}")
    print(f"[G.I.L. VAULT] Credential saved for: {service}")


def get_credential(service: str) -> tuple[str, str] | None:
    """Return (username, password) for a service, or None if not stored."""
    service = service.lower().strip()
    raw = keyring.get_password(KEYRING_NS, service)
    if not raw or "||" not in raw:
        return None
    username, password = raw.split("||", 1)
    return username, password


def list_services() -> list[str]:
    """Return all services with stored credentials."""
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute("SELECT service FROM credentials ORDER BY service").fetchall()
    return [r[0] for r in rows]


def delete_credential(service: str) -> bool:
    """Remove a stored credential. Returns True if it existed."""
    service = service.lower().strip()
    try:
        keyring.delete_password(KEYRING_NS, service)
    except Exception:
        pass
    with sqlite3.connect(DB_PATH) as conn:
        result = conn.execute(
            "DELETE FROM credentials WHERE service = ?", (service,)
        )
        conn.commit()
        return result.rowcount > 0
