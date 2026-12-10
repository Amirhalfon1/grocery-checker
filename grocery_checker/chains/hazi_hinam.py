"""Hatzi Hinam: https://shop.hazi-hinam.co.il/Prices (public, no login).

The portal ignores its store filter, so we page through the price-file listing
(newest first) and pick the newest PriceFull per store.
"""
from __future__ import annotations

import functools
import re

from grocery_checker.net import fetch, fetch_text
from grocery_checker.parse import parse_stores

CHAIN_ID = "7290700100008"
NAME = "חצי חינם"
_LIST = "https://shop.hazi-hinam.co.il/Prices?p={page}&t={type}"
_TYPE_PRICES, _TYPE_PROMOS, _TYPE_STORES = 1, 2, 3
_FILE_RE = re.compile(r'(https://[^"\']+/regulatories/((?:PriceFull|PromoFull|StoresFull|Stores)[\d-]+)\.gz)')
_MAX_PAGES = 15


def _files(type_: int, page: int) -> list[tuple[str, str]]:
    return [(name, url) for url, name in _FILE_RE.findall(fetch_text(_LIST.format(page=page, type=type_)))]


@functools.lru_cache(maxsize=4)
def _latest_full(type_: int = _TYPE_PRICES, prefix: str = "PriceFull") -> dict[int, str]:
    latest: dict[int, tuple[str, str]] = {}
    for page in range(1, _MAX_PAGES + 1):
        files = _files(type_, page)
        if not files:
            break
        for name, url in files:
            if not name.startswith(prefix):
                continue
            parts = name.split("-")  # PriceFull<chain>-<sub>-<store>-<date>-<time>
            store, stamp = int(parts[2]), "-".join(parts[3:])
            if store not in latest or stamp > latest[store][0]:
                latest[store] = (stamp, url)
    return {s: u for s, (_, u) in latest.items()}


def fetch_stores() -> list[dict]:
    files = sorted(_files(_TYPE_STORES, 1))
    if not files:
        raise RuntimeError("Hatzi Hinam: no Stores file found")
    return parse_stores(fetch(files[-1][1]))


def _latest_price_full() -> dict[int, str]:
    return _latest_full(_TYPE_PRICES, "PriceFull")


def fetch_prices(store_id: int) -> bytes:
    url = _latest_price_full().get(store_id)
    if not url:
        raise RuntimeError(f"Hatzi Hinam: no recent PriceFull for store {store_id}")
    return fetch(url)


def fetch_promos(store_id: int) -> bytes:
    url = _latest_full(_TYPE_PROMOS, "PromoFull").get(store_id)
    if not url:
        raise RuntimeError(f"Hatzi Hinam: no recent PromoFull for store {store_id}")
    return fetch(url)
