"""Chains on url.publishedprices.co.il (Cerberus web client).

The chains publish a public username (no password) on the Ministry of Economy's
price-transparency page, e.g. osherad / yohananof / RamiLevi.
Flow: GET /login (csrf) -> POST /login/user -> GET /file (new csrf) ->
POST /file/json/dir (JSON listing) -> GET /file/d/<name>.
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

from grocery_checker.net import USER_AGENT
from grocery_checker.parse import parse_stores

_BASE = "https://url.publishedprices.co.il"
_CSRF = re.compile(r'<meta name="csrftoken"[^>]*content="([^"]+)"', re.I)


def _store_of(filename: str) -> int | None:
    """PriceFull<chain>-[<sub>-]<store>-<YYYYMMDD>-<HHMMSS> or ...-<store>-<YYYYMMDDHHMM>."""
    candidates = []
    for p in filename.split(".")[0].split("-")[1:]:
        if len(p) >= 8 and p.isdigit():
            break
        if p.isdigit():
            candidates.append(p)
    return int(candidates[-1]) if candidates else None


def _stamp(filename: str) -> str:
    return "".join(p for p in filename.split(".")[0].split("-")[1:] if len(p) >= 6 and p.isdigit())


class Session:
    def __init__(self, username: str, password: str = "", folder: str = "/"):
        self.username, self.password, self.folder = username, password, folder
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self.csrf = ""
        self._files: list[str] | None = None

    def _req(self, path: str, data: dict | None = None, timeout: int = 120) -> bytes:
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(_BASE + path, data=body, headers={"User-Agent": USER_AGENT})
        with self.opener.open(req, timeout=timeout) as resp:
            return resp.read()

    def login(self) -> None:
        m = _CSRF.search(self._req("/login").decode("utf-8", "replace"))
        if not m:
            raise RuntimeError("publishedprices: csrf token not found on login page")
        self._req("/login/user", {"r": "", "username": self.username, "password": self.password,
                                  "Submit": "Sign in", "csrftoken": m.group(1)})
        m = _CSRF.search(self._req("/file").decode("utf-8", "replace"))
        if not m:
            raise RuntimeError(f"publishedprices: login failed for {self.username}")
        self.csrf = m.group(1)

    def files(self) -> list[str]:
        if self._files is None:
            if not self.csrf:
                self.login()
            raw = self._req("/file/json/dir", {"sEcho": "1", "iDisplayStart": "0",
                                               "iDisplayLength": "100000", "cd": self.folder,
                                               "csrftoken": self.csrf})
            rows = json.loads(raw).get("aaData") or []
            self._files = [r.get("fname") or r.get("name") for r in rows if r.get("type") == "file"]
        return self._files

    def download(self, name: str) -> bytes:
        return self._req("/file/d/" + urllib.parse.quote(name), timeout=300)


def _credentials() -> dict:
    """data/credentials.json: {"<username>": "<password>"} for chains whose public login has a password.
    The user fills this in herself; nothing is stored in the code."""
    if os.environ.get("GC_CREDENTIALS"):  # on a server: the same JSON, kept as a secret
        try:
            return json.loads(os.environ["GC_CREDENTIALS"])
        except ValueError:
            return {}
    path = Path(__file__).resolve().parents[2] / "data" / "credentials.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


class PublishedPricesChain:
    def __init__(self, chain_id: str, name: str, username: str, needs_password: bool = False, folder: str = "/"):
        self.CHAIN_ID, self.NAME, self.username = chain_id, name, username
        self.needs_password, self.folder = needs_password, folder
        self._session: Session | None = None

    @property
    def session(self) -> Session:
        if self._session is None:
            password = _credentials().get(self.username, "")
            if self.needs_password and not password:
                raise RuntimeError(f"{self.NAME}: חסרה סיסמה ב-data/credentials.json עבור המשתמש {self.username}")
            self._session = Session(self.username, password, self.folder)
        return self._session

    def fetch_stores(self) -> list[dict]:
        stores = sorted((f for f in self.session.files() if f.lower().startswith("stores")), key=_stamp)
        if not stores:
            raise RuntimeError(f"{self.NAME}: no Stores file")
        return parse_stores(self.session.download(stores[-1]))

    def _latest(self, prefix: str, store_id: int) -> bytes:
        mine = [f for f in self.session.files()
                if f.lower().startswith(prefix) and _store_of(f) == store_id]
        if not mine:
            raise RuntimeError(f"{self.NAME}: no {prefix} for store {store_id}")
        return self.session.download(max(mine, key=_stamp))

    def fetch_prices(self, store_id: int) -> bytes:
        return self._latest("pricefull", store_id)

    def fetch_promos(self, store_id: int) -> bytes:
        return self._latest("promofull", store_id)


osher_ad = PublishedPricesChain("7290103152017", "אושר עד", "osherad")
yohananof = PublishedPricesChain("7290803800003", "יוחננוף", "yohananof")
rami_levy = PublishedPricesChain("7290058140886", "רמי לוי", "RamiLevi")
dor_alon = PublishedPricesChain("7290492000005", "דור אלון / AM:PM", "doralon")
tiv_taam = PublishedPricesChain("7290873255550", "טיב טעם", "TivTaam")
keshet = PublishedPricesChain("7290785400000", "קשת טעמים", "Keshet")
stop_market = PublishedPricesChain("7290639000004", "סטופ מרקט", "Stop_Market")
politzer = PublishedPricesChain("7291059100008", "פוליצר", "politzer")
fresh_market = PublishedPricesChain("7290876100000", "פרשמרקט / סופר דוש", "freshmarket")
cofix = PublishedPricesChain("7291056200008", "סופר קופיקס", "SuperCofixApp")
# Public logins that have a password (published on the Ministry's page) — read from data/credentials.json.
yellow = PublishedPricesChain("7290644700005", "יילו (פז)", "Paz_bo", needs_password=True)
salach_dabach = PublishedPricesChain("7290526500006", "סאלח דבאח", "SalachD", needs_password=True)
super_yuda = PublishedPricesChain("7290058198450", "סופר יודה", "yuda_ho", needs_password=True, folder="/Yuda")
