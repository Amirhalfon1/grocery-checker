"""Super-Pharm: https://prices.super-pharm.co.il (public, no login).

The listing is an MVC grid filtered by query string (Category-equals, Date-equals, page).
"""
from __future__ import annotations

import functools
import re
from datetime import date, timedelta

from grocery_checker.net import fetch, fetch_text
from grocery_checker.parse import parse_stores

CHAIN_ID = "7290172900007"
NAME = "סופר-פארם"
_BASE = "https://prices.super-pharm.co.il"
_LINK = re.compile(r'href="(/Download/((?:PriceFull|PromoFull|Stores)[\d-]+)\.gz[^"]*)"')
_MAX_PAGES = 40


def _list(category: str, day: date) -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    for page in range(1, _MAX_PAGES + 1):
        html = fetch_text(f"{_BASE}/?Category-equals={category}&Date-equals={day:%d/%m/%Y}&page={page}")
        new = {name: _BASE + href.replace("&amp;", "&") for href, name in _LINK.findall(html)}
        new = {k: v for k, v in new.items() if k not in seen}
        if not new:
            break
        seen.update(new)
    return list(seen.items())


def _recent(category: str) -> list[tuple[str, str]]:
    today = date.today()
    return _list(category, today) or _list(category, today - timedelta(days=1))


@functools.lru_cache(maxsize=4)
def _latest_full(category: str = "PriceFull") -> dict[int, str]:
    latest: dict[int, tuple[str, str]] = {}
    for name, url in _recent(category):
        parts = name.split("-")  # PriceFull<chain>-<sub>-<store>-<date>-<time>
        store, stamp = int(parts[2]), "-".join(parts[3:])
        if store not in latest or stamp > latest[store][0]:
            latest[store] = (stamp, url)
    return {s: u for s, (_, u) in latest.items()}


def fetch_stores() -> list[dict]:
    files = sorted(_recent("Stores"))
    if not files:
        raise RuntimeError("Super-Pharm: no Stores file")
    return parse_stores(fetch(files[-1][1]))


def _latest_price_full() -> dict[int, str]:
    return _latest_full("PriceFull")


def fetch_promos(store_id: int) -> bytes:
    url = _latest_full("PromoFull").get(store_id)
    if not url:
        raise RuntimeError(f"Super-Pharm: no recent PromoFull for store {store_id}")
    return fetch(url)


def fetch_prices(store_id: int) -> bytes:
    url = _latest_price_full().get(store_id)
    if not url:
        raise RuntimeError(f"Super-Pharm: no recent PriceFull for store {store_id}")
    return fetch(url)
