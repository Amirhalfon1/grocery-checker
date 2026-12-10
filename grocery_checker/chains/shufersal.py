"""Shufersal: https://prices.shufersal.co.il (public, no login)."""
from __future__ import annotations

import html
import re

from grocery_checker.net import fetch, fetch_text
from grocery_checker.parse import parse_stores

CHAIN_ID = "7290027600007"
NAME = "שופרסל"
_LIST_URL = "https://prices.shufersal.co.il/FileObject/UpdateCategory?catID={cat}&storeId={store}&page=1"
_CAT_PRICE_FULL = 2
_CAT_STORES = 5
_FILE_RE = re.compile(r'href="(https://[^"]+/([A-Za-z]+\d{13}-[\d-]+)\.(?:gz|xml)[^"]*)"')


def _latest(cat: int, store: int, prefix: str) -> str:
    page = fetch_text(_LIST_URL.format(cat=cat, store=store))
    files = [
        (name, html.unescape(url))
        for url, name in _FILE_RE.findall(page)
        if name.lower().startswith(prefix.lower())
    ]
    if not files:
        raise RuntimeError(f"Shufersal: no {prefix} file found for store {store}")
    # Filenames end with -YYYYMMDD[-HHMM...]; lexical max of the suffix is the newest.
    return max(files, key=lambda f: f[0].split("-", 2)[-1])[1]


def fetch_stores() -> list[dict]:
    return parse_stores(fetch(_latest(_CAT_STORES, 0, "Stores")))


def fetch_prices(store_id: int) -> bytes:
    return fetch(_latest(_CAT_PRICE_FULL, store_id, "PriceFull"))


def fetch_promos(store_id: int) -> bytes:
    return fetch(_latest(4, store_id, "PromoFull"))
