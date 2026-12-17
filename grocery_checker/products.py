"""Product catalog derived from the downloaded price files: brand, display name, size.

Chains describe the same barcode differently ("קוטג' 5%", "קוטג תנובה גביע 250"), and the
ManufacturerName field is often the factory rather than the brand ("מחלבת אלון תבור").
We merge all rows of a barcode and pick:
- name: the most informative name (most words, reasonable length)
- brand: a cleaned manufacturer name that also appears in one of the product names,
  falling back to the most common cleaned manufacturer
- size: the most common quantity + unit, normalized (1000 גרם -> 1 ק"ג)
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from grocery_checker.db import DB
from grocery_checker.text import normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    item_code TEXT PRIMARY KEY, name TEXT, brand TEXT, size TEXT,
    is_weighted INTEGER, search_text TEXT, store_count INTEGER,
    base_qty REAL, base_kind TEXT  -- size in grams / ml / units, for price per 100 g
);
-- how many different manufacturers use a word in their product names: brand words are rare, type words common
CREATE TABLE IF NOT EXISTS name_words (word TEXT PRIMARY KEY, brands INTEGER);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

_JUNK_BRANDS = {"", "לא ידוע", "unknown", "כללי", "שונות", "0", "-", "ללא"}
_COMPANY_SUFFIX = re.compile(r'\s*(בע"?מ|בעמ|בע״מ|בע"?|ltd\.?|inc\.?|\(\d+\))\s*$', re.I)
_COMPANY_WORDS = re.compile(r"\b(מפעלי|תעשיות|שיווק|יבוא|ישראל|השקעות|גרופ|מרכז שיתופי.*|ובניו|מזון)\b")

_UNITS = {
    "גרם": "גרם", "ג": "גרם", "גר": "גרם", "קילוגרם": 'ק"ג', 'ק"ג': 'ק"ג', "קג": 'ק"ג',
    "מיליליטר": 'מ"ל', 'מ"ל': 'מ"ל', "מל": 'מ"ל', "ליטר": "ליטר", "ל": "ליטר",
    "גרמים": "גרם", "קילוגרמים": 'ק"ג', "kg": 'ק"ג', "מיליליטרים": 'מ"ל', "ליטרים": "ליטר", "יחידו": "יח'",
    "יחידות": "יח'", "יחידה": "יח'", "יח": "יח'", "מטרים": "מטר", "מטר": "מטר",
}


def clean_brand(s: str) -> str:
    s = (s or "").strip()
    if s.lower() in _JUNK_BRANDS:
        return ""
    for _ in range(2):
        s = _COMPANY_SUFFIX.sub("", s).strip()
    short = _COMPANY_WORDS.sub(" ", s)
    short = " ".join(short.split())
    return (short or s)[:24].strip()


def format_size(quantity: float | None, unit: str, weighted: bool) -> str:
    if weighted:
        return 'לפי ק"ג'
    unit = _UNITS.get((unit or "").strip().replace("'", "").lower(), "")
    if not quantity or quantity <= 0 or not unit:
        return ""
    # Some chains put kilograms/liters in a grams/ml field ("1.2 גרם" for a 1.2 kg pack).
    if unit == "גרם" and quantity < 5 and quantity != int(quantity):
        unit = 'ק"ג'
    if unit == 'מ"ל' and quantity < 5 and quantity != int(quantity):
        unit = "ליטר"
    if unit == "גרם" and quantity >= 1000:
        quantity, unit = quantity / 1000, 'ק"ג'
    if unit == 'מ"ל' and quantity >= 1000:
        quantity, unit = quantity / 1000, "ליטר"
    if unit == "יח'" and quantity == 1:
        return ""
    q = f"{quantity:.2f}".rstrip("0").rstrip(".")
    return f"{q} {unit}"


def base_size(quantity: float | None, unit: str) -> tuple[float, str] | None:
    """(amount, kind): grams, ml or units, for comparing price per 100 g / 100 ml / unit."""
    u = _UNITS.get((unit or "").strip().replace("'", "").lower(), "")
    if not quantity or quantity <= 0 or not u:
        return None
    if u in ("גרם", 'מ"ל') and quantity < 5 and quantity != int(quantity):  # kg/l written in a g/ml field
        quantity *= 1000
    if u in ('ק"ג', "ליטר") and quantity >= 50:  # the opposite: "500 ליטר" of shampoo is 500 ml
        quantity /= 1000
    return {"גרם": (quantity, "g"), 'ק"ג': (quantity * 1000, "g"), 'מ"ל': (quantity, "ml"),
            "ליטר": (quantity * 1000, "ml"), "יח'": (quantity, "u")}.get(u)


# Chains that cut product names at a fixed length ("…1ליטר שיבו" instead of "שיבולת שועל").
NAME_LIMITS = {"carrefour": 20, "osher_ad": 20, "rami_levy": 20, "super_pharm": 40}


def is_truncated(chain: str, name: str) -> bool:
    limit = NAME_LIMITS.get(chain)
    return bool(limit) and len(name) >= limit - 1


_PACK_COUNT = re.compile(r"\s*\(\d{1,3}\)\s*$")  # "קורנפלקס 850 גר' (8)": units per carton, noise


def display_name(name: str) -> str:
    return _PACK_COUNT.sub("", name or "").strip()


def clean_name(name: str, chain: str = "", truncated: bool | None = None) -> str:
    """Drop the half word a chain left at the end of a cut name."""
    name = display_name(" ".join(name.split()).rstrip(" ."))
    if truncated is None:
        truncated = is_truncated(chain, name) if chain else len(name) in (19, 20, 39, 40)
    if truncated and " " in name:
        name = name.rsplit(" ", 1)[0].rstrip(" .,-/")
    return name


def _pick_name(names: Counter, cut: set) -> str:
    """Prefer complete (not cut) names with enough words; cut names lose their last half word."""
    def score(n: str):
        return (n not in cut, min(len(n.split()), 9), -abs(len(n) - 34), names[n])
    best = max(names, key=score)
    return clean_name(best, truncated=best in cut)


def _pick_brand(manufacturers: Counter, names: list[str]) -> str:
    cleaned = Counter()
    for m, c in manufacturers.items():
        b = clean_brand(m)
        if b:
            cleaned[b] += c
    norm_names = " ".join(normalize(n) for n in names)
    # The product type ("שמן", "חלב") is the first word of the name; a "brand" equal to it is noise.
    product_words = {normalize(n).split()[0] for n in names if normalize(n)}
    for b, _ in cleaned.most_common():
        first = normalize(b).split()[:1]
        if first and first[0] in norm_names and first[0] not in product_words:
            return b
    # Fall back to a brand word that appears in the product names of several chains.
    for b, _ in cleaned.most_common():
        if normalize(b).split()[:1] and normalize(b).split()[0] not in product_words:
            return b
    return ""


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[א-תa-z0-9%]+", (name or "").lower()) if len(w) > 1}


def join_short_codes(db: DB) -> int:
    """Some chains write only the end of a barcode ("1121894" for 7290001121894), so their price was a
    product of its own and never compared. Copy it (with its deals and history) to the full barcode.
    Short numbers are also a chain's own codes: the names must agree and the price be in the same range."""
    from grocery_checker import promos
    db.conn.executescript(promos.SCHEMA)
    shorts: dict[tuple, list] = defaultdict(list)
    for chain, code, name, price in db.conn.execute(
            "SELECT chain, item_code, max(name), avg(price) FROM prices "
            "WHERE length(item_code) BETWEEN 5 AND 7 AND NOT is_weighted GROUP BY 1, 2"):
        if code.isdigit():
            shorts["729000" + code.zfill(7)].append((chain, code, name, price))
    pairs = []
    for full, found in shorts.items():
        there = db.conn.execute("SELECT chain, name, price FROM prices WHERE item_code = ? AND NOT is_weighted", (full,)).fetchall()
        for chain, code, name, price in found:
            other = [r for r in there if r["chain"] != chain]
            if not other:
                continue
            usual, mine = sorted(r["price"] for r in other)[len(other) // 2], _words(name)
            same = any(len(mine & w) >= 2 and len(mine & w) >= 0.6 * min(len(mine), len(w))
                       for w in map(_words, {r["name"] for r in other}))
            if same and usual and 0.4 <= price / usual <= 2.5:
                pairs.append((chain, code, full))
    with db.conn:
        db.conn.execute("DELETE FROM code_alias")
        db.conn.executemany("INSERT INTO code_alias VALUES (?, ?, ?)", pairs)
        # a branch that also has the full barcode keeps its own price; running this again adds nothing
        db.conn.execute(
            "INSERT OR IGNORE INTO prices SELECT p.chain, p.store_id, a.full, p.name, p.name_norm, p.manufacturer, p.price, "
            "p.is_weighted, p.quantity, p.unit_qty FROM code_alias a JOIN prices p ON p.item_code = a.short AND p.chain = a.chain")
        cols = "promo_id, description, reward_type, min_qty, total_price, max_qty, second_unit, starts, ends, club, is_weighted"
        db.conn.execute(
            f"INSERT INTO promos (chain, store_id, item_code, {cols}) SELECT p.chain, p.store_id, a.full, "
            f"{', '.join('p.' + c.strip() for c in cols.split(','))} FROM code_alias a "
            "JOIN promos p ON p.item_code = a.short AND p.chain = a.chain WHERE NOT EXISTS (SELECT 1 FROM promos q "
            "WHERE q.item_code = a.full AND q.chain = p.chain AND q.store_id = p.store_id AND q.promo_id IS p.promo_id)")
        stores = db.conn.execute("SELECT a.chain, p.store_id, a.short, a.full FROM code_alias a "
                                 "JOIN prices p ON p.item_code = a.short AND p.chain = a.chain").fetchall()
        db.conn.executemany(
            "INSERT OR IGNORE INTO price_history SELECT chain, store_id, ?, day, price FROM price_history "
            "WHERE chain = ? AND store_id = ? AND item_code = ?", [(full, c, s, short) for c, s, short, full in stores])
    return len(pairs)


def rebuild(db: DB) -> int:
    db.conn.executescript(SCHEMA)
    join_short_codes(db)
    # the short twin stays (a saved list may hold it) but searches shouldn't show the product twice
    twins = {r[0] for r in db.conn.execute(
        "SELECT short FROM code_alias a GROUP BY short HAVING count(*) = "
        "(SELECT count(DISTINCT chain) FROM prices WHERE item_code = a.short)")}
    groups: dict[str, dict] = defaultdict(lambda: {
        "names": Counter(), "cut": set(), "mfr": Counter(), "size": Counter(), "weighted": 0, "stores": set()
    })
    cur = db.conn.execute(
        "SELECT chain, store_id, item_code, name, manufacturer, quantity, unit_qty, is_weighted FROM prices"
    )
    for chain, store_id, code, name, mfr, qty, unit, weighted in cur:
        g = groups[code]
        g["names"][name.strip()] += 1
        if is_truncated(chain, name.strip()):
            g["cut"].add(name.strip())
        g["mfr"][mfr or ""] += 1
        g["size"][(qty, unit)] += 1
        g["weighted"] += 1 if weighted else 0
        g["stores"].add((chain, store_id))

    rows = []
    word_brands: dict[str, set] = defaultdict(set)
    for code, g in groups.items():
        names = list(g["names"])
        weighted = g["weighted"] * 2 > sum(g["names"].values())
        sizes = [(s, c) for s, c in g["size"].most_common() if s[0]]
        size = format_size(sizes[0][0][0], sizes[0][0][1], weighted) if sizes else ('לפי ק"ג' if weighted else "")
        brand = _pick_brand(g["mfr"], names)
        search_text = "" if code in twins else " ".join(sorted({normalize(n) for n in names} | {normalize(brand)}))
        base = base_size(*sizes[0][0]) if sizes and not weighted else None
        rows.append((code, _pick_name(g["names"], g["cut"]), brand, size, int(weighted), search_text, len(g["stores"]),
                     base[0] if base else None, base[1] if base else None))
        for w in {w for n in names for w in normalize(n).split()}:
            if len(word_brands[w]) < 50:
                word_brands[w].add(brand or code)

    with db.conn:
        db.conn.execute("DROP TABLE IF EXISTS products")
        db.conn.executescript(SCHEMA)
        db.conn.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        db.conn.execute("DELETE FROM name_words")
        db.conn.executemany("INSERT INTO name_words VALUES (?, ?)", [(w, len(b)) for w, b in word_brands.items()])
        db.conn.execute("INSERT OR REPLACE INTO meta VALUES ('products_built', datetime('now'))")
    from grocery_checker import substitutes  # imports this module
    substitutes.build_index(db)
    return len(rows)


def ensure(db: DB) -> None:
    db.conn.executescript(SCHEMA)
    cols = {r[1] for r in db.conn.execute("PRAGMA table_info(products)")}
    if "base_qty" not in cols or not db.conn.execute("SELECT 1 FROM products LIMIT 1").fetchone():
        rebuild(db)


def info(db: DB, codes: list[str]) -> dict[str, dict]:
    ensure(db)
    if not codes:
        return {}
    q = ",".join("?" * len(codes))
    rows = db.conn.execute(f"SELECT * FROM products WHERE item_code IN ({q})", codes).fetchall()
    return {r["item_code"]: {"item_code": r["item_code"], "name": display_name(r["name"]), "brand": r["brand"],
                             "size": r["size"], "weighted": bool(r["is_weighted"]),
                             "base_qty": _sane(r["base_qty"], r["base_kind"]), "base_kind": r["base_kind"]} for r in rows}


def _sane(qty: float | None, kind: str | None) -> float | None:
    """Catalogs built before base_size() learned that "500 ליטר" means 500 ml."""
    return qty / 1000 if qty and kind in ("g", "ml") and qty >= 50_000 else qty


def unit_price(price: float | None, base_qty: float | None, base_kind: str | None) -> dict | None:
    """Price per 100 g / 100 ml, or per unit for packs of several units (paper towels: per roll)."""
    if price is None or not base_qty or base_kind not in ("g", "ml", "u"):
        return None
    if base_kind == "u":
        return {"value": round(price / base_qty, 2), "per": "יח׳"} if base_qty > 1 else None
    return {"value": round(price / base_qty * 100, 2), "per": "100 גרם" if base_kind == "g" else "100 מ״ל"}
