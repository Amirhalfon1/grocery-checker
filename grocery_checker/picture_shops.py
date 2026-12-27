"""Where to find pictures the big sources don't have: barcode -> picture address.

Small shops use the manufacturers' barcodes too, and some publish an open catalog with them. This
builds pictures.json (addresses only, no pictures) from those catalogs and from Victory
Online's product pages listed in its sitemap. Run it once in a while, on the home computer:

    python -m grocery_checker.picture_shops
"""
from __future__ import annotations

import gzip
import html
import json
import re
import sqlite3
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FILE = Path(__file__).with_name("pictures.json")
WOO = ["goodpharm.co.il", "www.banamashkaot.co.il", "www.hahishook.com", "www.kolboyehuda.co.il",
       "www.neto.org.il", "www.alcohome.co.il", "rusfood.co.il",
       "marketdavid.co.il", "www.vitamins4all.co.il", "www.sano.co.il"]
SHOPIFY = ["www.petpoint.co.il", "www.teimim.com", "www.mashkaot.co.il"]
# supermarkets that publish a list of their product pictures for search engines; most are the
# manufacturers' official packshots, with the barcode in the address. Only shops whose robots.txt allows it.
IMAGE_SITEMAPS = ["www.freshmarket.co.il", "www.superdosh.co.il", "www.tivtaam.co.il"]
VICTORY = "https://www.victoryonline.co.il"
VICTORY_CDN = "https://dlv1nnscfbvda.cloudfront.net/"


def _get(url: str) -> tuple[str, dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; grocery-pictures/1.0)",
                                               "Accept-Encoding": "gzip"})
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return body.decode("utf-8", "ignore"), r.headers
        except OSError as e:  # a small shop's server is sometimes slow; "not found" is final
            if attempt == 3 or getattr(e, "code", 500) < 500:
                raise
            time.sleep(5 * attempt)
    raise RuntimeError(url)


def _code(text) -> str:
    text = str(text or "").strip()
    return text.lstrip("0") if re.fullmatch(r"\d{8,14}", text) else ""


def _woo(host: str) -> dict[str, str]:
    out, page, pages = {}, 1, 1
    while page <= pages:
        body, headers = _get(f"https://{host}/wp-json/wc/store/v1/products?per_page=100&page={page}")
        pages = int(headers.get("X-WP-TotalPages") or 1)
        for p in json.loads(body):
            img = (p.get("images") or [{}])[0]
            # some shops keep the barcode only in the picture's file name
            in_name = re.match(r"(\d{12,13})(?!\d)", (img.get("src") or "").rsplit("/", 1)[-1])
            code = _code(p.get("sku")) or (_code(in_name.group(1)) if in_name else "")
            if code and img.get("src"):
                out[code] = img.get("thumbnail") or img["src"]
        page += 1
        time.sleep(0.5)
    return out


def _image_sitemap(host: str) -> dict[str, str]:
    out = {}
    for url in re.findall(r"<image:loc>(.*?)</image:loc>", _get(f"https://{host}/sitemap-image.xml")[0]):
        url = html.unescape(url)
        # "gs1-products/1522/large/<barcode>-…"; the "global" and "items" ones hold the site's own numbers
        m = re.search(r"/gs1-products/\d+/[a-z]+/(\d{8,14})(?!\d)", url)
        if m:
            out[_code(m.group(1))] = url.replace("/large/", "/medium/")
    return out


def _shopify(host: str) -> dict[str, str]:
    out = {}
    for page in range(1, 60):
        products = json.loads(_get(f"https://{host}/products.json?limit=250&page={page}")[0])["products"]
        if not products:
            break
        for p in products:
            for v in p["variants"]:
                img, code = v.get("featured_image") or (p["images"] or [{}])[0], _code(v.get("sku"))
                if code and img.get("src"):
                    out[code] = img["src"] + ("&" if "?" in img["src"] else "?") + "width=256"
        time.sleep(0.5)
    return out


def _victory_page(url: str) -> tuple[str, str] | None:
    time.sleep(0.3)  # gentle: three pages at a time
    try:
        page = _get(url)[0]
    except Exception:
        return None
    img = re.search(r'property="og:image" content="' + re.escape(VICTORY_CDN) + r'([^"]+)"', page)
    sku = re.search(r'(?:barcode|gtin13|gtin|sku)\\?"\s*:\s*\\?"(\d{8,14})', page)
    path = img and img.group(1)
    in_path = path and re.search(r"/(\d{8,14})[/_.]", path)
    code = _code((in_path or sku).group(1)) if path and (in_path or sku) else ""
    # the app already finds these two by the barcode alone
    if not code or path == f"media/product-images/{code}/{code}.jpg" or f"gs1/{code}/360/{code}_1.jpg" in page:
        return None
    return code, "v:" + path


def _full_codes(db) -> dict[str, str]:
    """Some chains write a shortened barcode ("1121894" for 7290001121894): "=" + the full one.
    Only when both names share most words, as short numbers also serve as a chain's own codes."""
    words = lambda n: {w for w in re.findall(r"[א-תa-z0-9%]+", (n or "").lower()) if len(w) > 1}
    names = dict(db.execute("SELECT item_code, name FROM products WHERE NOT is_weighted"))
    out = {}
    for code, name in names.items():
        full = "729000" + code.zfill(7)
        if 5 <= len(code) <= 7 and code.isdigit() and full in names:
            a, b = words(name), words(names[full])
            if len(a & b) >= 2 and len(a & b) >= 0.6 * min(len(a), len(b)):
                out[code] = "=" + full
    return out


_FILLER = set("קג ק ג במשקל משקל ארוז ארוזה ארוזים מחיר לקג גר של עם טרי טריה טריים ישראל תוצרת מהדרין כשר מובחר "
              "שקיל יח סוג א בלדי במגש מגש תפזורת בתפזורת".split())


def _bare(name: str) -> frozenset[str]:
    """"פלפל אדום ישראל" and "פלפל אדום במשקל" are the same thing; "קפוא" stays, it is another product."""
    return frozenset(w for w in re.findall(r"[א-ת0-9%]+", re.sub(r"[\"'`׳״]", "", name or "")) if w not in _FILLER)


def _weighed(db) -> dict[str, str]:
    """Fruit, vegetables, meat, fish and cheese by weight have a different code in every chain:
    Victory's pictures of them, for every product with the same name."""
    from grocery_checker import images

    def find(row):
        for code in dict.fromkeys((row[0], "729000" + row[0].zfill(7))):
            for path in (f"gs1/{code}/360/{code}_1.jpg", f"media/product-images/{code}/{code}.jpg"):
                try:
                    if images._is_image(images._victory_resized(path, 64)):
                        return _bare(row[1]), path
                except Exception:  # not there
                    pass
        return None

    rows = db.execute("SELECT p.item_code, max(p.name) FROM prices p JOIN products q USING (item_code) "
                      "WHERE p.chain = 'victory' AND q.is_weighted GROUP BY 1").fetchall()
    with ThreadPoolExecutor(4) as ex:
        by_name = {r[0]: r[1] for r in ex.map(find, rows) if r and r[0]}
    return {c: "v:" + by_name[_bare(n)] for c, n in db.execute("SELECT item_code, name FROM products WHERE is_weighted")
            if _bare(n) in by_name}


def build(db_path: Path, log=print) -> None:
    db = sqlite3.connect(db_path)
    known = {r[0] for r in db.execute("SELECT item_code FROM products")}
    old = json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    found: dict[str, str] = {}
    for fn, host in [(_woo, h) for h in WOO] + [(_shopify, h) for h in SHOPIFY] + [(_image_sitemap, h) for h in IMAGE_SITEMAPS]:
        try:
            got = {c: u for c, u in fn(host).items() if c in known}
            log(f"{host}: {len(got)}")
            found = {**got, **found}
        except Exception as e:  # one shop down: keep what we had from before
            log(f"{host}: נכשל ({e})")
    found = {**_full_codes(db), **_weighed(db), **found}
    urls = re.findall(r"<loc>([^<]+)", _get(VICTORY + "/sitemap/products.xml")[0])
    with ThreadPoolExecutor(3) as ex:
        for i, r in enumerate(ex.map(_victory_page, urls)):
            if r and r[0] in known:
                found[r[0]] = r[1]
            if i % 1000 == 0:
                log(f"victory {i}/{len(urls)} · {len(found)}")
    FILE.write_text(json.dumps(dict(sorted({**old, **found}.items())), ensure_ascii=False, indent=0), encoding="utf-8")
    log(f"נשמרו {len({**old, **found})} כתובות")


if __name__ == "__main__":
    from grocery_checker import service
    build(service.DATA / "prices.db")
