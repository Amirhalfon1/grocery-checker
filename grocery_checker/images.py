"""Product thumbnails by barcode, cached on disk.

Sources: clean studio packshots from the chains' public sites only (Rami Levy, Super-Pharm, small
shops with an open catalog, Victory, then Shufersal's product page). No picture sites filled by the public: those show hands and kitchens.
Misses are cached too (with the sources version, so a new source retries them once), and the user can
mark a picture as wrong.
"""
from __future__ import annotations

import json
import re
import threading
import urllib.parse
from pathlib import Path

from grocery_checker.net import fetch

_lock = threading.Lock()
_shufersal_slots = threading.Semaphore(2)  # the page loads many pictures at once: be gentle with the site
SOURCES = "v8"  # bump when a source is added: cached misses are tried again once


def _rami_levy(code: str) -> bytes | None:
    # imported products: the barcode's leading zeros are dropped in the prices, but not always in the picture's address
    for c in dict.fromkeys((code, code.zfill(12), code.zfill(13))):
        try:
            data = fetch(f"https://img.rami-levy.co.il/product/{c}/small.jpg", timeout=10, retries=0)
        except Exception:  # not there
            continue
        if _is_image(data):
            return data
    return None


def _super_pharm(code: str) -> bytes | None:
    """Super-Pharm's public product pictures, by barcode (cosmetics, pharmacy, baby, also food)."""
    return fetch(f"https://superpharmstorage.blob.core.windows.net/hybris/products/desktop/small/{code}.jpg",
                 timeout=10, retries=0)


_shops: dict[str, str] | None = None


def _addresses() -> dict[str, str]:
    global _shops
    if _shops is None:
        here, found = Path(__file__).parent, {}
        for name in ("pictures.json", "produce.json"):
            if (here / name).exists():
                found.update(json.loads((here / name).read_text(encoding="utf-8")))
        _shops = found  # only when complete: several pictures are asked for at once
    return _shops


def _from_shops(code: str, width: int = 256) -> bytes | None:
    """Small shops with an open catalog, and Victory pictures whose address isn't the barcode:
    the addresses were collected once by picture_shops.py, so this costs a single request."""
    where = _addresses().get(code)
    if not where:
        return None
    if where.startswith("v:"):
        return _victory_resized(where[2:], width)
    if width > 256:
        if "/gs1-products/" not in where:
            return None
        where = where.replace("/medium/", "/large/")
    return _slim(fetch(urllib.parse.quote(where, safe=":/?&=%,+"), timeout=10, retries=0))


def _slim(data: bytes | None) -> bytes | None:
    """Some official packshots are saved for print: a 20 KB picture with a 550 KB color profile, which the
    screen doesn't need. Leaves out the profile and the editing notes; the picture itself is untouched."""
    if not data or len(data) < 100_000 or data[:2] != b"\xff\xd8":
        return data
    out, i = bytearray(data[:2]), 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        end = i + 2 + int.from_bytes(data[i + 2:i + 4], "big")
        if data[i + 1] == 0xDA:  # from here on: the picture
            return bytes(out + data[i:])
        if data[i + 1] not in (0xE1, 0xE2, 0xED):
            out += data[i:end]
        i = end
    return data


def _victory_resized(path: str, width: int) -> bytes:
    url = urllib.parse.quote(f"https://dlv1nnscfbvda.cloudfront.net/{path}", safe="")
    return fetch(f"https://www.victoryonline.co.il/_next/image?url={url}&w={width}&q=100", timeout=10, retries=0)


def _victory(code: str, width: int = 256) -> bytes | None:
    """Victory Online's product pictures (mostly the manufacturers' official GS1 packshots), by barcode.
    The originals are up to 2 MB; the site itself serves them resized (about 20 KB at this width)."""
    for path in (f"gs1/{code}/360/{code}_1.jpg", f"media/product-images/{code}/{code}.jpg"):
        try:
            data = _victory_resized(path, width)
        except Exception:  # not there
            continue
        if _is_image(data):
            return data
    return None


def _is_image(data: bytes | None) -> bool:
    return bool(data) and (data[:3] == b"\xff\xd8\xff" or data[:4] in (b"\x89PNG", b"RIFF"))


def _shufersal(code: str) -> bytes | None:
    """The product picture on Shufersal's public product page (only products Shufersal sells)."""
    with _shufersal_slots:
        try:
            page = fetch(f"https://www.shufersal.co.il/online/he/p/P_{code}", timeout=10, retries=0)
        except RuntimeError:  # 404: not sold there
            return None
        m = re.search(rb'https://res\.cloudinary\.com/shufersal/[^"\' ]+?_P_' + code.encode() + rb'_\d+\.(?:png|jpg)', page)
        return fetch(m.group(0).decode(), timeout=10, retries=0) if m else None


def get(cache_dir: Path, code: str) -> bytes | None:
    known = _addresses().get(code, "")
    own = code.isdigit() and len(code) >= 8
    if not own and not known:  # a chain's own code
        return None
    if known.startswith("="):  # a shortened barcode: the picture of the full one
        bad = cache_dir / f"{code}.none"
        return None if bad.exists() and bad.read_text() == "bad" else get(cache_dir, known[1:])
    cache_dir.mkdir(parents=True, exist_ok=True)
    img, miss = cache_dir / f"{code}.jpg", cache_dir / f"{code}.none"
    if img.exists():
        return img.read_bytes()
    if miss.exists():
        # "bad" = she marked the picture as wrong; an older version = tried before a source was added
        if miss.read_text() in ("bad", SOURCES):
            return None
        miss.unlink(missing_ok=True)
    # a short code means something else in every chain: only the address collected for it
    # ("veg-lemon": one picture for every lemon, whatever its code; see produce.json)
    for source in (_rami_levy, _super_pharm, _victory, _from_shops, _shufersal) if own else (_from_shops,):
        try:
            data = source(code)
        except Exception:
            data = None
        if _is_image(data):
            with _lock:
                img.write_bytes(data)
            return data
    miss.write_text(SOURCES)
    return None


def get_large(cache_dir: Path, code: str) -> bytes | None:
    """A sharper picture for the enlarged view (Rami Levy has 1024px); otherwise the regular one."""
    small = get(cache_dir, code)
    known = _addresses().get(code, "")
    if known.startswith("="):
        code = known[1:]
    if not small:
        return None  # no picture, or she marked it as wrong
    big_dir = cache_dir / "large"
    big_dir.mkdir(parents=True, exist_ok=True)
    big = big_dir / f"{code}.jpg"
    if big.exists():
        return big.read_bytes()
    if len(code) < 8 or not code.isdigit():
        try:
            data = _from_shops(code, 640)
        except Exception:
            data = None
        if not _is_image(data):
            return small
        with _lock:
            big.write_bytes(data)
        return data
    try:
        data = fetch(f"https://img.rami-levy.co.il/product/{code}/large.jpg", timeout=10, retries=0)
    except Exception:
        data = None
    if not data:
        try:
            data = fetch(f"https://superpharmstorage.blob.core.windows.net/hybris/products/desktop/large/{code}.jpg",
                         timeout=10, retries=0)
        except Exception:
            data = None
    if not data:
        try:
            data = _from_shops(code, 640)
        except Exception:
            data = None
    data = data or _victory(code, 640)
    if data and data[:3] == b"\xff\xd8\xff":
        with _lock:
            big.write_bytes(data)
        return data
    return small


def mark_bad(cache_dir: Path, code: str) -> None:
    if not code.isdigit() and code not in _addresses():
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    with _lock:
        (cache_dir / f"{code}.jpg").unlink(missing_ok=True)
        (cache_dir / f"{code}.none").write_text("bad")
