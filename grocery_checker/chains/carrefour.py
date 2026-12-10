"""Carrefour (formerly Yeinot Bitan): https://prices.carrefour.co.il (public, no login)."""
from __future__ import annotations

import functools
import json
import re

from grocery_checker.net import fetch, fetch_text
from grocery_checker.parse import parse_stores

CHAIN_ID = "7290055700007"
NAME = "קרפור"
_BASE = "https://prices.carrefour.co.il"


@functools.lru_cache(maxsize=1)
def _listing() -> tuple[str, list[str]]:
    page = fetch_text(_BASE + "/")
    path = re.search(r"const\s+path\s*=\s*'([^']+)'", page)
    files = re.search(r"const\s+files\s*=\s*(\[.*?\]);", page, re.S)
    if not path or not files:
        raise RuntimeError("Carrefour: unexpected page format")
    return path.group(1), [f["name"] for f in json.loads(files.group(1))]


def _store_of(filename: str) -> int | None:
    parts = filename.split(".")[0].split("-")
    if len(parts) == 5:  # PriceFull<chain>-<sub>-<store>-<date>-<time>
        return int(parts[2])
    if len(parts) == 3:  # old format PriceFull<chain>-<store>-<datetime>
        return int(parts[1])
    return None


def fetch_stores() -> list[dict]:
    path, files = _listing()
    stores = sorted(f for f in files if f.startswith("Stores"))
    if not stores:
        raise RuntimeError("Carrefour: no Stores file in today's listing")
    return parse_stores(fetch(f"{_BASE}/{path}/{stores[-1]}"))


def _latest(prefix: str, store_id: int) -> bytes:
    path, files = _listing()
    mine = sorted(f for f in files if f.startswith(prefix) and _store_of(f) == store_id)
    if not mine:
        raise RuntimeError(f"Carrefour: no {prefix} file today for store {store_id}")
    return fetch(f"{_BASE}/{path}/{mine[-1]}")


def fetch_prices(store_id: int) -> bytes:
    return _latest("PriceFull", store_id)


def fetch_promos(store_id: int) -> bytes:
    return _latest("PromoFull", store_id)
