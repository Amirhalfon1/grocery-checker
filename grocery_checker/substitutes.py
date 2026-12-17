"""Cheaper substitutes for a product: same kind of product, cheaper per 100 g / 100 ml / unit.

"Same kind" without category data:
- type words = the first two words of the name that many manufacturers use ("תוסף כביסה",
  "שעועית ירוקה"), skipping brand words ("וניש", "תנובה") and sizes;
- the substitute must contain those words, so "אבקת כביסה" is not offered for "תוסף כביסה";
- form words must match both ways (frozen / canned / diet / organic / gluten free ...),
  and so must fat or alcohol percentages ("3%");
- same kind of size (weight / volume / units), within 0.4x–2.5x of the original.
"""
from __future__ import annotations

import functools
import re
import threading

from grocery_checker.products import display_name
from grocery_checker.text import normalize, stem

_SIZE_WORDS = {"גרם", "גר", "ג", "קג", "ק", "ליטר", "ל", "מל", "יח", "יחידות", "מארז", "בקבוק", "פחית",
               "גביע", "שקית", "בשקית", "אריזה", "בטעם", "טעם", "רב", "בתוספת", "עם", "ללא", "מארז", "חדש", "מבצע", "ב", "ו", "של", "עם", "את", "x"}
_FORMS = [  # each group: the original and the substitute must agree
    {"קפוא", "קפואה", "קפואים", "קפואות", "מוקפא", "מוקפאת", "מוקפאים"},
    {"שימורים", "בשימורים", "משומר", "משומרת", "קופסא", "קופסה"},
    {"דיאט", "זירו", "לייט", "light", "zero", "diet"},
    {"אורגני", "אורגנית", "אורגניים", "אורגניות"},
    {"גלוטן"},
    {"טבעוני", "טבעונית", "צמחי", "צמחית", "צמחוני", "צמחונית", "הצומח"},
    {"מתוק", "ממותק", "ממותקת"},
    {"מלוח", "מלוחים", "מלוחה"},
    {"חריף", "חריפה"},
    {"יבש", "יבשה", "מיובש", "מיובשת"},
    {"נוזל", "נוזלי", "ג'ל", "גל"},
    {"אבקה", "אבקת"},
    {"תינוק", "תינוקות", "בייבי", "baby"},
    {"פרו", "חלבון", "protein"},
    {"מלא", "מלאה", "מלאים", "כוסמין", "שיפון"},
    {"מלבין", "מלבינה", "הלבנה", "מלבינים"},
    {"סנסיטיב", "רגיש", "רגישה", "sensitive"},
    {"בריסטה", "barista"},
    {"מרוכז", "מרוכזת"},
    {"חניכיים", "חניכים"},
]
# flavours / variants: if either product names one, both must name the same ones
_FLAVOURS = {"וניל", "שוקו", "שוקולד", "תות", "לימון", "מנטה", "קפה", "בננה", "תפוח", "אפרסק", "ענבים", "פטל",
             "קינמון", "דבש", "שקדים", "אגוזים", "בוטנים", "שום", "בצל", "פלפל", "עגבניות", "זיתים", "סלק",
             "תפוז", "אננס", "מנגו", "קוקוס", "לבנדר", "ורדים", "אקליפטוס", "טבעי", "מעושן", "ברביקיו", "חריף", "תירס"}
# words that start with ל but are not "for …" ("לבן" = white, "לחות" = moist)
_NOT_PURPOSE = {"לבן", "לבנה", "לבנים", "לבנות", "לימון", "לחם", "לחמי", "לחמניות", "לחות", "לחה", "ליטר", "לייט",
                "לבנדר", "לוז", "ליים", "לביבות", "לקט", "לוטוס", "לאטה", "לגו", "לבבות", "ללא", "לייף", "לונג",
                "לחמית", "לבנה", "לאבנה", "ליצ'י", "לקריץ", "לחמנייה", "לוף", "לפת", "לביא"}
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _built(db) -> str:
    row = db.conn.execute("SELECT value FROM meta WHERE key = 'products_built'").fetchone()
    return row[0] if row else ""


@functools.lru_cache(maxsize=1)
def _word_stats(built: str):
    from grocery_checker.service import open_db
    db = open_db()
    brands = {r[0]: r[1] for r in db.conn.execute("SELECT word, brands FROM name_words")}
    brand_words = set()
    for (b,) in db.conn.execute("SELECT DISTINCT brand FROM products WHERE brand != ''"):
        brand_words.update(normalize(b).split())
    return brands, brand_words


def _type_words(name: str, brand: str, stats) -> list[str]:
    df, brand_words = stats
    own = set(normalize(brand).split())
    if " - " in name:  # "דזיטול - נוזל מחטא…": the part before the dash is the brand
        head, name = name.split(" - ", 1)
        own |= set(normalize(head).split())
    out = []
    for w in normalize(name).split():
        if any(ch.isdigit() for ch in w) or len(w) < 2 or w in _SIZE_WORDS or w in own:
            continue
        if df.get(w, 0) < 8 or (w in brand_words and df.get(w, 0) < 30):
            continue
        out.append(w)
        if len(out) == 2:
            break
    return out


def _forms(name: str) -> tuple:
    words = set(normalize(name).split()) | set(name.lower().split())
    words |= {w[1:] for w in words if w[:1] in "וב" and len(w) > 3}  # "ובטעם", "בוניל"
    return (tuple(bool(words & g) for g in _FORMS) + (tuple(sorted(_PCT.findall(name))),)
            + (tuple(sorted(words & _FLAVOURS)),))


def _purpose(name: str) -> list[str]:
    """"מטליות לחות לפרקטים" -> ["פרקט"]: what the product is for; a substitute must be for the same thing."""
    out = []
    for w in normalize(name).split():
        if w.startswith("ל") and len(w) >= 4 and w not in _NOT_PURPOSE and not any(c.isdigit() for c in w):
            out.append(stem(w[1:]))
    return out


# words that change between pack sizes of the same product (kashrut marks, "small pack", "new")
_PACK_NOISE = {"x", "*", "-", "מהדרין", "בדצ", "בד\"צ", "שומן", "גבינת", "גבינה", "בקטנה", "חדש", "משפחתי",
               "משפחתית", "חיסכון", "גדול", "גדולה", "קטן", "קטנה", "ענק", "מגה"}


_QTY = re.compile(r"\d+(?:[.,]\d+)?\s*(?:גרם|גר|ג'|ק\"ג|קג|ק\"ג|ליטר|ל'|מ\"ל|מל|יח'|יחידות|ג\b|ל\b)")


def _core(name: str) -> frozenset:
    """The name's words without sizes and counts (percentages stay: 5% is not 9%). The same product in
    another pack has the same words, in any order ("קוטג' 5% תנובה 250 גרם" / "קוטג' תנובה 5% 500 גרם")."""
    # "4+" / "+4" (diaper size 4 plus) is another product than size 4; normalize() would drop the "+"
    name = re.sub(r"\+\s*(\d+)|(\d+)\s*\+", lambda m: f" {m.group(1) or m.group(2)}פלוס ", display_name(name))
    words = normalize(_QTY.sub(" ", name)).split()
    out = set()
    for i, w in enumerate(words):
        if w in _SIZE_WORDS or w in _PACK_NOISE:
            continue
        # "5%", "%100", "+4" (diaper size 4+) are part of the product, not its pack size
        if any(ch.isdigit() for ch in w) and "%" not in w and "פלוס" not in w:
            nxt = words[i + 1] if i + 1 < len(words) else ""
            # a number with a unit is the pack size; a bare one ("מידה 6", "20 סמ") is part of the product
            if nxt in _SIZE_WORDS or not w.replace(".", "").isdigit():
                continue
        out.add(w)
    return frozenset(out)


def find(db, code: str, area_prices, limit: int = 3, exclude: set | None = None,
         paid: float | None = None, any_price: bool = False) -> list[dict]:
    """area_prices(codes) -> {code: {"min":..}}. Returns cheaper substitutes, cheapest per unit first.

    Two kinds: the same product in a bigger/smaller pack (same brand, same name without the size),
    and a product of the same kind from another brand (type words, form, flavour and purpose match)."""
    p = db.conn.execute("SELECT * FROM products WHERE item_code = ?", (code,)).fetchone()
    if not p or p["is_weighted"] or not p["base_qty"]:
        return []
    cands, same_ids = [], set()
    ensure_index(db)
    core = _core(p["name"])
    if len(core) >= 2:
        for r in db.conn.execute(
                "SELECT p.* FROM product_cores c JOIN products p USING (item_code) "
                "WHERE c.core = ? AND p.base_kind = ? AND p.item_code != ? ORDER BY p.rowid",
                (_core_key(core), p["base_kind"], code)):
            # generic two-word names ("קפסולות קפה") must also be the same brand
            if (r["base_qty"] and r["base_qty"] != p["base_qty"]
                    and (len(core) >= 3 or (p["brand"] and r["brand"] == p["brand"]))
                    and 0.2 <= r["base_qty"] / p["base_qty"] <= 6 and not (exclude and r["item_code"] in exclude)):
                cands.append(r)
                same_ids.add(r["item_code"])
    words = _type_words(p["name"], p["brand"], _word_stats(_built(db)))
    rows = []
    if len(words) >= 2:  # one word ("סלק") is not enough to know what kind of product this is
        stems = [stem(w) for w in words]
        longest = max(stems, key=len)
        forms = _forms(p["name"])
        purpose = _purpose(p["name"])
        rows = [r for r in db.conn.execute(
            "SELECT * FROM products WHERE item_code IN (SELECT item_code FROM product_words WHERE word >= ? AND word < ?) "
            "AND search_text LIKE ? AND base_kind = ? AND is_weighted = 0 AND item_code != ? ORDER BY rowid",
            (stems[0], stems[0] + "\uffff", f"%{longest}%", p["base_kind"], code))]
    for r in rows:
        if r["item_code"] in same_ids:
            continue
        n = normalize(r["name"])
        if not all(s in n for s in stems) or not (0.4 <= r["base_qty"] / p["base_qty"] <= 2.5):
            continue
        # the type words must come early in the name (not "רוטב ... שעועית ירוקה")
        first = n.split()[:5]
        if not any(w.startswith(stems[0]) for w in first) or _forms(r["name"]) != forms:
            continue
        if any(pp not in n for pp in purpose):  # "לפרקטים" needs a parquet product, not a floor one
            continue
        if exclude and r["item_code"] in exclude:
            continue
        cands.append(r)
    if not cands:
        return []
    prices = area_prices([code] + [r["item_code"] for r in cands[:300]])
    if code not in prices and not any_price:
        return []
    per = 100 if p["base_kind"] in ("g", "ml") else 1
    # compare with what the user would actually pay for one unit (deals included), not the shelf price
    # (any_price: the product itself isn't sold there – list what is, whatever the price)
    mine = (paid if paid else prices[code]["min"]) / p["base_qty"] * per if code in prices else None
    out = []
    for r in cands[:300]:
        pr = prices.get(r["item_code"])
        if not pr:
            continue
        unit = pr["min"] / r["base_qty"] * per
        same = r["item_code"] in same_ids
        if any_price or unit <= mine * (0.95 if same else 0.9):
            out.append({"other_size": same, "item_code": r["item_code"], "name": display_name(r["name"]), "size": r["size"], "price": pr["min"],
                        "unit_price": round(unit, 2), "orig_unit_price": round(mine, 2) if mine else None,
                        "per": {"g": "100 גרם", "ml": "100 מ\"ל", "u": "יחידה"}[p["base_kind"]],
                        "chains": sorted(pr["chains"]), "saving_pct": round(100 * (1 - unit / mine)) if mine else None})
    out.sort(key=lambda x: x["unit_price"])
    seen, unique = set(), []
    for x in out:
        k = normalize(x["name"])
        if k not in seen:
            seen.add(k)
            unique.append(x)
    return unique[:limit]


_QUERY_STOP = {"אל", "בדצ", "בדץ", "לכל", "בלי", "סוגת", "ערכת", "מארז", "שקיקים", "יחידות", "במלח", "מן"}


def search_queries(db, code: str = "", name: str = "") -> list[str]:
    """What to search for when looking for substitutes: the product type and its form, without the brand.
    "דורות ג'ינג'ר כתוש קפוא 70 גרם" -> ["גינגר כתוש קפוא", "גינגר קפוא", "גינגר כתוש", "גינגר"]."""
    brand = ""
    if code:
        p = db.conn.execute("SELECT name, brand FROM products WHERE item_code = ?", (code,)).fetchone()
        if p:
            name, brand = p["name"], p["brand"]
    if not name:
        return []
    df, brand_words = _word_stats(_built(db))
    own = set(normalize(brand).split())
    clean = display_name(name)
    if " - " in clean:  # "סטארבקס - קפסולות קפה": the part before the dash is the brand
        head, clean = clean.split(" - ", 1)
        own |= set(normalize(head).split())
    cands = [w for w in normalize(_QTY.sub(" ", clean)).split()
             if not any(c.isdigit() for c in w) and len(w) >= 2 and w not in _SIZE_WORDS and w not in own
             and w not in _PACK_NOISE and w not in _QUERY_STOP and not any(w in g for g in _FORMS)]
    # the product type is a word many brands use ("שניצל", "מרכך"); a brand name is used by few
    top = sorted(cands, key=lambda w: -df.get(w, 0))[:2]
    words = [w for w in cands if w in top and df.get(w, 0) >= 5] or cands[:1]
    words = list(dict.fromkeys(words))
    norm = normalize(name).split()
    form = [w for w in norm if any(w in g for g in _FORMS) and w not in words][:1]
    out = [" ".join(words + form), " ".join(words[:1] + form), " ".join(words), " ".join(words[:1])]
    return [q for q in dict.fromkeys(out) if q]


_core_key = lambda core: " ".join(sorted(core))
_index_lock = threading.Lock()


def build_index(db) -> None:
    """Two lookup tables over the catalog, so finding substitutes doesn't read all the products each time:
    product_cores – the name without sizes (the same product in other packs has the same core);
    product_words – the first five words of the name (what kind of product it is)."""
    cores, words = [], []
    for code, name, qty in db.conn.execute("SELECT item_code, name, base_qty FROM products WHERE is_weighted = 0"):
        core = _core(name)
        if len(core) >= 2 and qty:
            cores.append((_core_key(core), code))
        words += [(w, code) for w in set(normalize(name).split()[:5])]
    with db.conn:
        for t, col, rows in (("product_cores", "core", cores), ("product_words", "word", words)):
            db.conn.execute(f"DROP TABLE IF EXISTS {t}")
            db.conn.execute(f"CREATE TABLE {t} ({col} TEXT, item_code TEXT, PRIMARY KEY ({col}, item_code)) WITHOUT ROWID")
            db.conn.executemany(f"INSERT OR IGNORE INTO {t} VALUES (?, ?)", sorted(rows))
        db.conn.execute("INSERT OR REPLACE INTO meta VALUES ('index_built', ?)", (_built(db),))


def ensure_index(db) -> None:
    """Normally built with the catalog; a database made by an older version gets it once here."""
    ready = lambda: (db.conn.execute("SELECT value FROM meta WHERE key = 'index_built'").fetchone() or [None])[0] == _built(db)
    if not ready():
        with _index_lock:
            if not ready():
                build_index(db)


def other_sizes(db, codes: list[str]) -> dict[str, list[dict]]:
    """The same product in other pack sizes (same rules as in find): code -> products."""
    ensure_index(db)
    mine, by_core = {}, {}
    for r in _by_codes(db, "SELECT * FROM products WHERE is_weighted = 0 AND base_qty > 0 AND item_code IN ({q})", codes):
        core = _core(r["name"])
        if len(core) >= 2:
            mine[r["item_code"]] = (core, r)
    keys = list({_core_key(core) for core, _ in mine.values()})
    for r in _by_codes(db, "SELECT c.core, p.* FROM product_cores c JOIN products p USING (item_code) "
                           "WHERE c.core IN ({q}) ORDER BY p.rowid", keys):
        by_core.setdefault(r["core"], []).append(r)
    out = {}
    for code, (core, p) in mine.items():
        got = [r for r in by_core.get(_core_key(core), [])
               if r["item_code"] != code and r["base_kind"] == p["base_kind"] and r["base_qty"] != p["base_qty"]
               and 0.2 <= r["base_qty"] / p["base_qty"] <= 6
               and (len(core) >= 3 or (p["brand"] and r["brand"] == p["brand"]))]
        if got:
            out[code] = got
    return out


def _by_codes(db, sql: str, values: list[str]):
    for i in range(0, len(values), 900):
        chunk = values[i:i + 900]
        yield from db.conn.execute(sql.format(q=",".join("?" * len(chunk))), chunk)
