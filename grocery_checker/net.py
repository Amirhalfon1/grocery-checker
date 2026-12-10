from __future__ import annotations

import gzip
import io
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

USER_AGENT = "grocery-checker/0.1"


def fetch(url: str, timeout: int = 90, retries: int = 2, data: dict | None = None) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            body = urllib.parse.urlencode(data).encode() if data is not None else None
            req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last_err = e
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"failed to fetch {url}: {last_err}")


def fetch_text(url: str) -> str:
    return fetch(url).decode("utf-8", errors="replace")


def unpack(raw: bytes) -> bytes:
    """Return raw XML bytes from a .gz / .zip / plain payload."""
    if raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            return zf.read(zf.namelist()[0])
    return raw
