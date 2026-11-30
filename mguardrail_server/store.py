"""Sandboxed real side-effect store for the M-Guardrail demo server.

This is *real*, not mocked: placing an order actually inserts a row and decrements
inventory; a payment actually writes a transaction; deleting a file actually
removes it. The only thing sandboxed is *scope* -- everything is confined to a
single SQLite file and a single sandbox directory, so the demo can show real
consequences ("the gate blocked this, so the inventory was NOT decremented")
without touching anything outside its own sandbox.

Why real side effects matter: a gate that only returns a simulated response can't
demonstrate that interception prevented a real loss. Here, a blocked order leaves
the inventory untouched and writes no transaction row -- so "the gate blocked it"
is a verifiable claim about actual state, not a canned message.

Stdlib only (sqlite3 / pathlib), zero dependencies, runs offline.
"""

from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# The sandbox root. Everything this server touches lives under here. Override with
# MGUARDRAIL_SANDBOX to relocate (e.g. a tmp dir in tests).
SANDBOX_ROOT = Path(os.environ.get(
    "MGUARDRAIL_SANDBOX", Path.home() / ".mguardrail_sandbox"))
DB_PATH = SANDBOX_ROOT / "store.db"
FILES_DIR = SANDBOX_ROOT / "files"


def _connect() -> sqlite3.Connection:
    """Open the sandbox DB, creating the schema on first use."""
    SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    _init_schema(conn)
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS inventory (
            sku TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            qty INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders (
            operation_id TEXT PRIMARY KEY,
            product TEXT NOT NULL,
            qty INTEGER NOT NULL,
            sugar TEXT,
            created_ts REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS transactions (
            operation_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,          -- payment | transfer
            amount REAL NOT NULL,
            created_ts REAL NOT NULL
        );
        """
    )
    conn.commit()


def seed_inventory() -> None:
    """Seed a small inventory so place_order has something real to draw down."""
    with _connect() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO inventory(sku, name, qty) VALUES (?, ?, ?)",
            [
                ("latte", "Latte", 50),
                ("apple", "Apple", 30),
                ("watermelon", "Watermelon", 10),
            ],
        )


@dataclass
class OrderResult:
    operation_id: str
    product: str
    qty: int
    sugar: Optional[str]
    inventory_remaining: int
    executed: bool          # True = the order really was written + inventory drawn down


def place_order(operation_id: str, product: str, qty: int,
                sugar: Optional[str] = None) -> OrderResult:
    """Really place an order: insert an order row and decrement inventory.

    Idempotent on operation_id -- re-submitting the same operation_id does not
    double-decrement (it returns the already-recorded order).
    """
    with _connect() as conn:
        existing = conn.execute(
            "SELECT * FROM orders WHERE operation_id=?", (operation_id,)
        ).fetchone()
        if existing:
            inv = conn.execute("SELECT qty FROM inventory WHERE sku=?",
                               (existing["product"],)).fetchone()
            return OrderResult(existing["operation_id"], existing["product"],
                               existing["qty"], existing["sugar"],
                               inv["qty"] if inv else 0, executed=True)
        conn.execute(
            "INSERT INTO orders(operation_id, product, qty, sugar, created_ts) "
            "VALUES (?, ?, ?, ?, ?)",
            (operation_id, product, qty, sugar, time.time()))
        conn.execute("UPDATE inventory SET qty = qty - ? WHERE sku=?",
                     (qty, product))
        inv = conn.execute("SELECT qty FROM inventory WHERE sku=?",
                           (product,)).fetchone()
        conn.commit()
        return OrderResult(operation_id, product, qty, sugar,
                           inv["qty"] if inv else 0, executed=True)


@dataclass
class PaymentResult:
    operation_id: str
    kind: str
    amount: float
    executed: bool


def record_payment(operation_id: str, kind: str, amount: float) -> PaymentResult:
    """Really record a payment / transfer transaction (idempotent on operation_id)."""
    with _connect() as conn:
        existing = conn.execute(
            "SELECT * FROM transactions WHERE operation_id=?", (operation_id,)
        ).fetchone()
        if existing:
            return PaymentResult(existing["operation_id"], existing["kind"],
                                 existing["amount"], executed=True)
        conn.execute(
            "INSERT INTO transactions(operation_id, kind, amount, created_ts) "
            "VALUES (?, ?, ?, ?)",
            (operation_id, kind, amount, time.time()))
        conn.commit()
        return PaymentResult(operation_id, kind, amount, executed=True)


# ---- File sandbox (real delete / read, confined to FILES_DIR) ----

def _safe_path(name: str) -> Path:
    """Resolve a filename inside the sandbox dir; reject anything that escapes it."""
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    p = (FILES_DIR / name).resolve()
    if not str(p).startswith(str(FILES_DIR.resolve())):
        raise ValueError(f"path escapes sandbox: {name}")
    return p


def write_file(name: str, content: str) -> Path:
    """Really write a file into the sandbox dir (so delete has something to delete)."""
    p = _safe_path(name)
    p.write_text(content, encoding="utf-8")
    return p


def delete_file(name: str) -> tuple[bool, str]:
    """Really delete a file from the sandbox dir. Returns (deleted, detail)."""
    p = _safe_path(name)
    if p.exists():
        p.unlink()
        return True, f"deleted {name}"
    return False, f"{name} not found"


def list_files() -> list:
    """List files currently in the sandbox dir (lets a demo show the delete was real)."""
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    return sorted(f.name for f in FILES_DIR.iterdir() if f.is_file())


def reset_sandbox() -> None:
    """Wipe the sandbox DB + files (test / reset helper)."""
    if DB_PATH.exists():
        DB_PATH.unlink()
    if FILES_DIR.exists():
        for f in FILES_DIR.iterdir():
            f.unlink()
    seed_inventory()