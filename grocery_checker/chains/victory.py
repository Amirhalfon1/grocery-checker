"""Victory: laibcatalog.co.il JSON API (public, no login)."""
from __future__ import annotations

import functools
import json

from grocery_checker.net import fetch
from grocery_checker.parse import parse_stores

CHAIN_ID = "7290696200003"
NAME = "ויקטורי"
_BASE = "https://laibcatalog.co.il/webapi"


@functools.lru_cache(maxsize=1)
def _files() -> list[dict]:
    return json.loads(fetch(f"{_BASE}/api/getfiles?edi={CHAIN_ID}"))


def _latest(file_type: str, branch: int | None = None) -> str:
    mine = [f for f in _files() if f.get("fileType", "").lower() == file_type
            and (branch is None or f.get("branchNumber") == branch)]
    if not mine:
        raise RuntimeError(f"Victory: no {file_type} file" + (f" for store {branch}" if branch else ""))
    return f"{_BASE}/{CHAIN_ID}/{max(mine, key=lambda f: f['fileDate'])['fileName']}"


def fetch_stores() -> list[dict]:
    return parse_stores(fetch(_latest("stores")))


def fetch_prices(store_id: int) -> bytes:
    return fetch(_latest("pricefull", store_id))


def fetch_promos(store_id: int) -> bytes:
    return fetch(_latest("promofull", store_id))
