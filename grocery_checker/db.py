from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS stores (
    chain TEXT, store_id INTEGER, name TEXT, address TEXT, city TEXT,
    PRIMARY KEY (chain, store_id)
);
CREATE TABLE IF NOT EXISTS prices (
    chain TEXT, store_id INTEGER, item_code TEXT, name TEXT, name_norm TEXT,
    manufacturer TEXT, price REAL, is_weighted INTEGER, quantity REAL, unit_qty TEXT,
    PRIMARY KEY (chain, store_id, item_code)
);
CREATE INDEX IF NOT EXISTS prices_code ON prices (item_code);
-- shelf price changes: one row each time a product's price in a branch changes (and when first seen)
CREATE TABLE IF NOT EXISTS price_history (
    chain TEXT, store_id INTEGER, item_code TEXT, day TEXT, price REAL,
    PRIMARY KEY (chain, store_id, item_code, day)
) WITHOUT ROWID;
-- a chain that writes a shortened barcode: its prices and deals are also kept under the full one
CREATE TABLE IF NOT EXISTS code_alias (chain TEXT, short TEXT, full TEXT, PRIMARY KEY (chain, short));
CREATE TABLE IF NOT EXISTS fetches (
    chain TEXT, store_id INTEGER, fetched_at TEXT,
    PRIMARY KEY (chain, store_id)
);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._seed_history()

    def _seed_history(self) -> None:
        """First run with history: today's prices are the starting point."""
        if self.conn.execute("SELECT 1 FROM price_history LIMIT 1").fetchone():
            return
        with self.conn:
            if self.conn.execute("SELECT 1 FROM price_history LIMIT 1").fetchone():
                return
            self.conn.execute(
                "INSERT OR IGNORE INTO price_history SELECT p.chain, p.store_id, p.item_code, "
                "substr(coalesce(f.fetched_at, datetime('now', 'localtime')), 1, 10), p.price "
                "FROM prices p LEFT JOIN fetches f ON f.chain = p.chain AND f.store_id = p.store_id")

    def replace_stores(self, chain: str, stores: list[dict]) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM stores WHERE chain = ?", (chain,))
            self.conn.executemany(
                "INSERT OR REPLACE INTO stores VALUES (?, ?, ?, ?, ?)",
                [(chain, s["store_id"], s["name"], s["address"], s["city"]) for s in stores],
            )

    def stores(self, chain: str | None = None) -> list[sqlite3.Row]:
        if chain:
            return self.conn.execute("SELECT * FROM stores WHERE chain = ?", (chain,)).fetchall()
        return self.conn.execute("SELECT * FROM stores").fetchall()

    def is_fresh(self, chain: str, store_id: int, max_age: timedelta) -> bool:
        row = self.conn.execute(
            "SELECT fetched_at FROM fetches WHERE chain = ? AND store_id = ?", (chain, store_id)
        ).fetchone()
        return bool(row) and datetime.now() - datetime.fromisoformat(row[0]) < max_age

    def replace_prices(self, chain: str, store_id: int, rows: list[tuple]) -> None:
        old = dict(self.conn.execute("SELECT item_code, price FROM prices WHERE chain = ? AND store_id = ?",
                                     (chain, store_id)).fetchall())
        today = datetime.now().strftime("%Y-%m-%d")
        changed = [(chain, store_id, r[2], today, r[6]) for r in rows if old.get(r[2]) != r[6]]
        with self.conn:
            # keep the price history: only what changed since the last download
            self.conn.executemany("INSERT OR REPLACE INTO price_history VALUES (?, ?, ?, ?, ?)", changed)
            self.conn.execute("DELETE FROM prices WHERE chain = ? AND store_id = ?", (chain, store_id))
            self.conn.executemany(
                "INSERT OR REPLACE INTO prices VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO fetches VALUES (?, ?, ?)",
                (chain, store_id, datetime.now().isoformat(timespec="seconds")),
            )

    def history(self, chain: str, store_ids: list[int], codes: list[str], since: str) -> dict:
        """(store_id, item_code) -> [(day, price)] for the price in effect from `since` on:
        the last change before `since` plus every change after it."""
        if not codes or not store_ids:
            return {}
        out: dict[tuple, list] = {}
        qs, qc = ",".join("?" * len(store_ids)), ",".join("?" * len(codes))
        for r in self.conn.execute(
                f"SELECT store_id, item_code, day, price FROM price_history WHERE chain = ? "
                f"AND store_id IN ({qs}) AND item_code IN ({qc}) ORDER BY day", (chain, *store_ids, *codes)):
            h = out.setdefault((r[0], r[1]), [])
            if r[2] <= since and h and h[-1][0] <= since:
                h.pop()  # an older price that was replaced before `since`
            h.append((r[2], r[3]))
        return out

    def history_start(self) -> str | None:
        row = self.conn.execute("SELECT min(day) FROM price_history").fetchone()
        return row[0] if row else None

    def fetched_at(self, chain: str, store_id: int) -> str | None:
        row = self.conn.execute(
            "SELECT fetched_at FROM fetches WHERE chain = ? AND store_id = ?", (chain, store_id)
        ).fetchone()
        return row[0] if row else None
