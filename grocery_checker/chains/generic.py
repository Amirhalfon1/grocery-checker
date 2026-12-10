"""Reusable adapters for the price-file portals that several chains share.

- BinaChain:        <prefix>.binaprojects.com (POST MainIO_Hok.aspx listing, Download.aspx -> JSON SPath)
- LaibcatalogChain: laibcatalog.co.il JSON API (Victory, Mahsanei Hashuk, H. Cohen)
- PublishPriceChain: prices.<site>.co.il pages with an embedded `const files = [...]` list (Carrefour, Quik)
"""
from __future__ import annotations

import json
import re
import threading

from grocery_checker.net import fetch, fetch_text
from grocery_checker.parse import parse_stores


def _stamp(name: str) -> str:
    return "".join(p for p in name.split(".")[0].split("-")[1:] if len(p) >= 6 and p.isdigit())


def _store_of(name: str) -> int | None:
    """PriceFull<chain>-[<sub>-]<store>-<YYYYMMDD>[-<HHMMSS>] -> store."""
    nums = []
    for p in name.split(".")[0].split("-")[1:]:
        if len(p) >= 8 and p.isdigit():
            break
        if p.isdigit():
            nums.append(p)
    return int(nums[-1]) if nums else None


class BinaChain:
    _TYPES = {"stores": 1, "pricefull": 4, "promofull": 5}

    def __init__(self, key: str, chain_id: str, name: str, prefix: str):
        self.KEY, self.CHAIN_ID, self.NAME = key, chain_id, name
        self.base = f"https://{prefix}.binaprojects.com"

    def _list(self, kind: str, store: int | str = "") -> list[str]:
        rows = json.loads(fetch(f"{self.base}/MainIO_Hok.aspx",
                                data={"WStore": str(store), "WDate": "", "WFileType": str(self._TYPES[kind])}))
        return [r["FileNm"] for r in rows if r.get("FileNm", "").lower().startswith(kind)]

    def _download(self, name: str) -> bytes:
        link = json.loads(fetch(f"{self.base}/Download.aspx?FileNm={name}"))[0]["SPath"]
        return fetch(link.replace("\\", "/"))

    def _latest(self, kind: str, store: int | str = "") -> bytes:
        files = [f for f in self._list(kind, store) if store == "" or _store_of(f) == int(store)]
        if not files:
            raise RuntimeError(f"{self.NAME}: no {kind}" + (f" for store {store}" if store != "" else ""))
        return self._download(max(files, key=_stamp))

    def fetch_stores(self) -> list[dict]:
        return parse_stores(self._latest("stores"))

    def fetch_prices(self, store_id: int) -> bytes:
        return self._latest("pricefull", store_id)

    def fetch_promos(self, store_id: int) -> bytes:
        return self._latest("promofull", store_id)


class LaibcatalogChain:
    _BASE = "https://laibcatalog.co.il/webapi"

    def __init__(self, key: str, chain_id: str, name: str):
        self.KEY, self.CHAIN_ID, self.NAME = key, chain_id, name
        self._files: list[dict] | None = None
        self._lock = threading.Lock()

    def files(self) -> list[dict]:
        with self._lock:
            if self._files is None:
                self._files = json.loads(fetch(f"{self._BASE}/api/getfiles?edi={self.CHAIN_ID}"))
        return self._files

    def _latest(self, file_type: str, branch: int | None = None) -> bytes:
        mine = [f for f in self.files() if f.get("fileType", "").lower() == file_type
                and (branch is None or f.get("branchNumber") == branch)]
        if not mine:
            raise RuntimeError(f"{self.NAME}: no {file_type}" + (f" for store {branch}" if branch else ""))
        return fetch(f"{self._BASE}/{self.CHAIN_ID}/{max(mine, key=lambda f: f['fileDate'])['fileName']}")

    def fetch_stores(self) -> list[dict]:
        return parse_stores(self._latest("stores"))

    def fetch_prices(self, store_id: int) -> bytes:
        return self._latest("pricefull", store_id)

    def fetch_promos(self, store_id: int) -> bytes:
        return self._latest("promofull", store_id)


class PublishPriceChain:
    def __init__(self, key: str, chain_id: str, name: str, site: str):
        self.KEY, self.CHAIN_ID, self.NAME = key, chain_id, name
        self.base = f"https://prices.{site}.co.il"
        self._listing: tuple[str, list[str]] | None = None

    def listing(self) -> tuple[str, list[str]]:
        if self._listing is None:
            page = fetch_text(self.base + "/")
            path = re.search(r"const\s+path\s*=\s*'([^']*)'", page)
            files = re.search(r"const\s+files\s*=\s*(\[.*?\]);", page, re.S)
            if not files:
                raise RuntimeError(f"{self.NAME}: unexpected page format")
            self._listing = (path.group(1) if path else ""), [f["name"] for f in json.loads(files.group(1))]
        return self._listing

    def _url(self, name: str) -> str:
        path = self.listing()[0].strip("/")
        return f"{self.base}/{path}/{name}" if path else f"{self.base}/{name}"

    def _latest(self, prefix: str, store_id: int | None = None) -> bytes:
        mine = [f for f in self.listing()[1] if f.lower().startswith(prefix)
                and (store_id is None or _store_of(f) == store_id)]
        if not mine:
            raise RuntimeError(f"{self.NAME}: no {prefix} today" + (f" for store {store_id}" if store_id else ""))
        return fetch(self._url(max(mine, key=_stamp)))

    def fetch_stores(self) -> list[dict]:
        return parse_stores(self._latest("stores"))

    def fetch_prices(self, store_id: int) -> bytes:
        return self._latest("pricefull", store_id)

    def fetch_promos(self, store_id: int) -> bytes:
        return self._latest("promofull", store_id)
