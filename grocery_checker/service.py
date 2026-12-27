"""Shared logic for the CLI and the web UI. Returns plain dicts (JSON-friendly)."""
from __future__ import annotations

import contextvars
import json
import statistics
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from grocery_checker import categories, products, promos, substitutes
from grocery_checker.chains import CHAINS, DEFAULT_CHAINS
from grocery_checker.cities import Cities
from grocery_checker.db import DB
from grocery_checker.matcher import ListItem, Match, candidates, match, parse_list, rank
from grocery_checker.optimizer import MIN_STORE_SAVING, Plan, apply_moves, best_plans, evaluate, fav_score, ref_prices
from grocery_checker.parse import iter_prices
from grocery_checker.text import normalize, stem, tokens

DATA = Path(__file__).resolve().parent.parent / "data"
LIST_FILE = Path(__file__).resolve().parent.parent / "shopping_list.txt"
DEFAULT_CITIES = ["ראשון לציון", "רחובות", "חולון", "נס ציונה"]


class UserError(Exception):
    pass


def open_db() -> DB:
    return DB(DATA / "prices.db")


def warm_up() -> None:
    """Right after the server starts: what the first calculation would otherwise wait for."""
    try:
        db = open_db()
        products.ensure(db)
        substitutes.ensure_index(db)
    except Exception as e:
        print(f"הכנה מראש נכשלה: {e}", flush=True)


def open_cities() -> Cities:
    return Cities(DATA / "cities.json")


def check_chains(names: list[str] | None) -> list[str]:
    names = names or DEFAULT_CHAINS
    bad = [n for n in names if n not in CHAINS]
    if bad:
        raise UserError(f"רשת לא מוכרת: {', '.join(bad)}. אפשרויות: {', '.join(CHAINS)}")
    return names


# a request limited to a few stores (the "mom" page: two Hazi Hinam stores), set per request thread
ONLY_STORES: contextvars.ContextVar[set | None] = contextvars.ContextVar("only_stores", default=None)


def city_filter(cities: Cities, names: list[str]):
    if not names:
        raise UserError("לא נבחרה עיר")
    try:
        resolved = [(cities.resolve(n), n) for n in names]
    except SystemExit as e:  # Cities.resolve exits on unknown names (CLI behaviour)
        raise UserError(str(e)) from None

    only = ONLY_STORES.get()

    def in_area(store) -> bool:
        if only is not None and (store["chain"], store["store_id"]) not in only:
            return False
        return any(cities.store_in_city(store, codes, canon) or cities.store_in_city(store, codes, raw)
                   for (codes, canon), raw in resolved)

    return in_area, [canon for (_, canon), _ in resolved]


def area_stores(db: DB, cities: Cities, city_names: list[str], chains: list[str] | None) -> dict:
    """(chain, store_id) -> store row, only for stores that have downloaded prices."""
    in_area, _ = city_filter(cities, city_names)
    info = {}
    for chain in check_chains(chains):
        for s in db.stores(chain):
            if in_area(s) and db.fetched_at(chain, s["store_id"]):
                info[(chain, s["store_id"])] = s
    return info


def cities_status(names: list[str]) -> list[dict]:
    """For each city: is it a real one, and are there branches with prices in it (prices are downloaded only for some)."""
    db, cities = open_db(), open_cities()
    out = []
    for n in names:
        try:
            priced = bool(area_stores(db, cities, [n], None))
        except UserError:
            out.append({"city": n, "known": False, "priced": False})
        else:
            out.append({"city": n, "known": True, "priced": priced})
    return out


def store_label(key, info) -> str:
    s = info[key]
    return f"{CHAINS[key[0]].NAME} {s['name']} ({s['address']})"


def run_update(city_names: list[str], chains: list[str] | None, log: Callable[[str], None],
               force: bool = False, max_age_hours: float = 12) -> None:
    db, cities = open_db(), open_cities()
    in_area, canon = city_filter(cities, city_names)
    log(f"אזור: {', '.join(canon)}")
    max_age = timedelta(hours=max_age_hours)
    for name in check_chains(chains):
        chain = CHAINS[name]
        try:
            stores = chain.fetch_stores()
        except Exception as e:
            # some days a chain publishes prices without its list of branches: use the last one we have
            stores = [dict(s) for s in db.stores(name)]
            log(f"  {'•' if stores else '✗'} {chain.NAME}: שגיאה בהורדת רשימת סניפים: {e}"
                + (" (ממשיכים עם הרשימה הקודמת)" if stores else ""))
            if not stores:
                continue
        else:
            db.replace_stores(name, stores)
        local = [s for s in stores if in_area(s)]
        log(f"  {chain.NAME}: {len(local)} סניפים באזור (מתוך {len(stores)})")
        for s in local:
            label = f"    {s['name']} ({s['address']})"
            parts = []
            if not force and db.is_fresh(name, s["store_id"], max_age):
                parts.append("מחירים מעודכנים")
            else:
                try:
                    rows = [
                        (name, s["store_id"], p["item_code"], p["name"], normalize(p["name"]),
                         p["manufacturer"], p["price"], int(p["is_weighted"]), p["quantity"], p["unit_qty"])
                        for p in iter_prices(chain.fetch_prices(s["store_id"]))
                    ]
                    db.replace_prices(name, s["store_id"], rows)
                    parts.append(f"{len(rows)} מוצרים")
                except Exception as e:
                    parts.append(f"✗ מחירים: {e}")
                time.sleep(0.3)
            if not force and promos.is_fresh(db, name, s["store_id"], max_age):
                parts.append("מבצעים מעודכנים")
            elif hasattr(chain, "fetch_promos"):
                try:
                    rows = list(promos.parse(chain.fetch_promos(s["store_id"])))
                    promos.replace(db, name, s["store_id"], rows)
                    parts.append(f"{len(rows)} פריטי מבצע")
                except Exception as e:
                    parts.append(f"✗ מבצעים: {e}")
                time.sleep(0.3)
            log(f"{label}: {', '.join(parts)}")
    log("בונה קטלוג מוצרים…")
    products.rebuild(db)
    log("סיום עדכון.")


def _area_rows(db: DB, codes: list[str], stores):
    """Shelf prices of these products in these branches (filtered inside SQLite: far fewer rows to handle)."""
    stores = list(stores)
    if not stores:
        return
    in_area = ",".join(["(?,?)"] * len(stores))
    area = [x for key in stores for x in key]
    for i in range(0, len(codes), 5000):
        chunk = codes[i:i + 5000]
        yield from db.conn.execute(
            f"SELECT chain, store_id, item_code, price FROM prices INDEXED BY prices_code "
            f"WHERE item_code IN ({','.join('?' * len(chunk))}) AND (chain, store_id) IN (VALUES {in_area})", (*chunk, *area))


def _area_prices(db: DB, codes: list[str], stores: set) -> dict[str, dict]:
    if not codes:
        return {}
    out: dict[str, dict] = {}
    for r in _area_rows(db, codes, stores):
        d = out.setdefault(r["item_code"], {"min": r["price"], "max": r["price"], "stores": 0, "chains": set(), "by_chain": {}, "by_store": {}})
        d["by_store"][(r["chain"], r["store_id"])] = r["price"]
        d["min"], d["max"] = min(d["min"], r["price"]), max(d["max"], r["price"])
        d["stores"] += 1
        name = CHAINS[r["chain"]].NAME
        d["chains"].add(name)
        d["by_chain"][name] = min(d["by_chain"].get(name, r["price"]), r["price"])  # cheapest branch of each chain
    return out


def _own_names(db: DB, rows: list, prices: dict[str, dict], fits: Callable[[str], bool], local: dict[str, list[str]]) -> list:
    """Codes the chains give themselves (sold by weight, or very short) can be a different product in each
    chain: 7290000006376 is bulgur in one and mascarpone in another. Only the chains whose own name fits the
    search count, under that name. Changes `prices` and `local` (code -> name to show); returns the rows left."""
    own = [r["item_code"] for r in rows if r["item_code"] in prices and
           (r["is_weighted"] or len(r["item_code"]) < 8 or r["item_code"].startswith("7290000000"))]
    names: dict[str, dict[tuple, tuple]] = {}
    for i in range(0, len(own), 500):
        part = own[i:i + 500]
        for x in db.conn.execute("SELECT item_code, chain, store_id, name, manufacturer FROM prices INDEXED BY prices_code "
                                 f"WHERE item_code IN ({','.join('?' * len(part))})", part):
            names.setdefault(x["item_code"], {})[(x["chain"], x["store_id"])] = (x["name"], x["manufacturer"])
    catalog, brands = {r["item_code"]: r["name"] for r in rows}, {r["item_code"]: r["brand"] or "" for r in rows}
    gone = set()
    for code in own:
        p, ok = prices[code], {}
        for key, price in p["by_store"].items():
            name, maker = names.get(code, {}).get(key, ("", ""))
            if fits(" ".join(stem(w) for w in tokens(f"{maker or ''} {name}"))):
                ok[key] = price
                local.setdefault(code, []).append(name.strip().rstrip("."))
        if not ok:
            gone.add(code)
        elif len(ok) < len(p["by_store"]):
            by_chain: dict[str, float] = {}
            for (chain, _), price in ok.items():
                n = CHAINS[chain].NAME
                by_chain[n] = min(by_chain.get(n, price), price)
            prices[code] = {"min": min(ok.values()), "max": max(ok.values()), "stores": len(ok), "chains": set(by_chain),
                            "by_chain": by_chain, "by_store": ok}
        elif fits(" ".join(stem(w) for w in tokens(f"{brands[code]} {catalog[code]}"))):
            local.pop(code, None)  # the same product everywhere: keep the catalog's fuller name
    return [r for r in rows if r["item_code"] not in gone]


def suggest(query: str, city_names: list[str], chains: list[str] | None, limit: int = 8,
            exact: bool = False) -> list[dict]:
    """Autocomplete / product search. A numeric query is treated as a barcode."""
    db, cities = open_db(), open_cities()
    products.ensure(db)
    info = area_stores(db, cities, city_names, chains)
    if not info:
        raise UserError("אין סניפים עם מחירים באזור. צריך לעדכן מחירים קודם.")
    query = query.strip()
    local: dict[str, list[str]] = {}  # code -> the store's own names (a page limited to a few stores)
    nm = lambda r: local[r["item_code"]][0] if r["item_code"] in local else r["name"]
    if query.isdigit() and len(query) >= 6:
        rows = db.conn.execute("SELECT * FROM products WHERE item_code = ?", (query.lstrip("0"),)).fetchall()
    else:
        toks = [stem(t) for t in tokens(query)]
        if not toks or len("".join(toks)) < 2:
            return []
        longest = max(toks, key=len)
        # short words ("פרו") must start a word, so they don't match inside others ("פרורי")
        # (exact: a short word must be a whole word – "פרו" is not "פרוס"; used for substitute searches)
        def has(t: str, text: str) -> bool:
            if len(t) > 3:
                return t in text
            return (" " + t + " ") in (" " + text + " ") if exact else (" " + t) in (" " + text)

        if ONLY_STORES.get() is None:
            rows = [r for r in db.conn.execute("SELECT * FROM products WHERE search_text LIKE ?", (f"%{longest}%",))
                    if all(has(t, r["search_text"]) for t in toks)]
        else:  # a page limited to a few stores: search their own product names (codes repeat across chains)
            for chain, sid in info:
                for code, pname in db.conn.execute("SELECT item_code, name FROM prices WHERE chain=? AND store_id=? AND name_norm LIKE ?",
                                                   (chain, sid, f"%{longest}%")):
                    if all(has(t, " ".join(stem(w) for w in tokens(pname))) for t in toks):
                        local.setdefault(code, []).append(pname.strip().rstrip("."))
            # real barcodes also match by their names in other chains ("סופט" finds "נייר טואלט ... soft");
            # shared internal codes (produce, "7290000000xxx") only by this store's own name
            sold = {r[0] for chain, sid in info for r in db.conn.execute(
                "SELECT p.item_code FROM products p JOIN prices s ON s.item_code = p.item_code AND s.chain = ? AND s.store_id = ? "
                "WHERE p.search_text LIKE ?", (chain, sid, f"%{longest}%"))}
            codes = list(local) + [c for c in sold if c not in local and len(c) >= 12 and not c.startswith("7290000000")]
            rows = [r for c in range(0, len(codes), 500) for r in db.conn.execute(
                f"SELECT * FROM products WHERE item_code IN ({','.join('?' * len(codes[c:c + 500]))})", codes[c:c + 500])
                if r["item_code"] in local or all(has(t, r["search_text"]) for t in toks)]
        # Short exact names ("עגבניה") before long variants ("עגבניות חתוכות דק"), then availability.
        def short_produce(r) -> bool:
            return bool(r["is_weighted"]) and len(normalize(nm(r)).split()) - len(toks) <= 1

        # Fresh produce with a plain name ("עגבניה") first, then by how many stores sell it.
        typed_first = tokens(query)[0]

        def first_word_exact(r) -> bool:  # "חלב" should beat "חלבה"
            return normalize(nm(r)).split()[:1] == [typed_first]

        rows.sort(key=lambda r: (not first_word_exact(r), not normalize(nm(r)).startswith(toks[0]),
                                 not short_produce(r), -r["store_count"], len(nm(r))))
        # a page limited to a couple of stores: most matches aren't sold there, so look further before cutting
        rows = rows[:max(80, limit * 2)] if ONLY_STORES.get() is None else rows[:3000]
    prices = _area_prices(db, [r["item_code"] for r in rows], set(info))
    if not query.isdigit() and ONLY_STORES.get() is None:
        rows = _own_names(db, rows, prices, lambda text: all(has(t, text) for t in toks), local)
    out: list[dict] = []
    shelves: dict[str, dict] = {}  # code -> branch -> regular price
    produce: dict[str, dict] = {}  # sold-by-weight items use chain-internal codes: merge them by name
    for r in rows:
        p = prices.get(r["item_code"])
        if not p:
            continue
        name = nm(r)
        entry = {"item_code": r["item_code"], "name": products.display_name(name), "brand": r["brand"], "size": r["size"],
                 "weighted": bool(r["is_weighted"]), "min": p["min"], "max": p["max"],
                 "stores": p["stores"], "chains": set(p["chains"]), "by_chain": dict(p["by_chain"])}
        shelves[r["item_code"]] = p["by_store"]
        if entry["weighted"]:
            key = normalize(name)
            if key in produce:
                m = produce[key]
                m["min"], m["max"] = min(m["min"], entry["min"]), max(m["max"], entry["max"])
                m["stores"] += entry["stores"]
                m["chains"] |= entry["chains"]
                for c, v in entry["by_chain"].items():
                    m["by_chain"][c] = min(m["by_chain"].get(c, v), v)
                continue
            entry["item_code"] = ""  # no pin: compared by name in every chain
            produce[key] = entry
        out.append(entry)
        if len(out) >= limit:
            break
    deals = promos.load(db, [e["item_code"] for e in out if e["item_code"]], set(info))
    sizes = products.info(db, [e["item_code"] for e in out if e["item_code"]])
    by_code: dict[str, dict] = {}
    for key, ds in deals.items():
        b = sizes.get(key[2]) or {}
        by_code.setdefault(key[2], {})[key] = [d for d in ds if promos.fits_size(d.description, b.get("base_qty"), b.get("base_kind"))]
    for e in out:
        e["chains"] = sorted(e["chains"])
        mine, shelf = by_code.get(e["item_code"], {}), shelves.get(e["item_code"], {})
        # each chain's own best deal (the search page filters by chain), and the best of them all
        e["deals"] = _chain_deals(mine, e["item_code"], shelf)
        e["deal"] = min(e["deals"].values(), key=lambda d: d["unit"], default=None)
        b = sizes.get(e["item_code"]) or {}
        e["unit"] = products.unit_price(e["min"], b.get("base_qty"), b.get("base_kind"))  # the full results page sorts by it
    return out


def _chain_deals(deals: dict, code: str, shelf: dict) -> dict[str, dict]:
    by: dict[str, dict] = {}
    for key, ds in deals.items():
        by.setdefault(key[0], {})[key] = ds
    found = (_best_area_deal(own, code, shelf) for own in by.values())
    return {d["chain"]: d for d in found if d}


def _best_area_deal(deals: dict, code: str, shelf: dict) -> dict | None:
    """The deal with the lowest unit price for this product anywhere in the area.
    shelf: the regular price in each branch – "1+1" is worth half the price of the branch that has it."""
    best = None
    for (chain, sid, c), ds in deals.items():
        price = shelf.get((chain, sid))
        if c != code or price is None:
            continue
        for d in ds:
            # deals with a condition ("מעל 100" = only in a basket over ₪100) are not a price you can count on
            if d.weighted or d.second_unit or d.min_purchase or not d.plausible(price):
                continue
            u = d.unit_price(price)
            if best is None or u < best[0]:
                best = (u, d, CHAINS[chain].NAME)
    return {**_deal_dict(best[1]), "chain": best[2], "unit": round(best[0], 2), "qty": best[1].min_qty} if best else None


def deal_items(code: str, chain_name: str, price: str, city_names: list[str], chains: list[str] | None,
               store_id: int = 0) -> list[dict]:
    """The other products of a deal shown in the search ("2 ב-14" in one chain): they can be mixed to reach it.
    store_id: only what this branch sells."""
    db, code = open_db(), code.lstrip("0")
    products.ensure(db)
    info = area_stores(db, open_cities(), city_names, chains)
    stores = sorted(k for k in info if CHAINS[k[0]].NAME == chain_name and store_id in (0, k[1]))
    if not stores or not code:
        return []
    chain, ids = stores[0][0], [k[1] for k in stores]
    q, now = ",".join("?" * len(ids)), datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    active = f"chain = ? AND store_id IN ({q}) AND (starts = '' OR starts <= ?) AND (ends = '' OR ends >= ?) AND NOT coalesce(club, 0)"
    same = lambda r: not promos.unsure(r["description"]) and _deal_dict(promos.Deal.from_row(r))["price"] == price
    # the same deal has the same number, name and terms in every branch
    groups = {(r["store_id"], r["promo_id"]) for r in db.conn.execute(
        f"SELECT * FROM promos INDEXED BY promos_item WHERE item_code = ? AND {active}", (code, chain, *ids, now, now)) if same(r)}
    db.conn.execute("CREATE INDEX IF NOT EXISTS promos_store ON promos (chain, store_id)")
    twins = {r[0] for r in db.conn.execute("SELECT short FROM code_alias WHERE chain = ?", (chain,))}
    found: dict[str, tuple] = {}  # code -> (shelf price, deal), at the branch where it is cheapest
    for sid, promo in groups:
        for r in db.conn.execute(
                "SELECT d.*, p.price AS shelf, p.name AS shelf_name FROM promos d INDEXED BY promos_store "
                "JOIN prices p ON p.chain = d.chain AND p.store_id = d.store_id AND p.item_code = d.item_code "
                "WHERE d.chain = ? AND d.store_id = ? AND d.promo_id = ?", (chain, sid, promo)):
            c = r["item_code"]
            if c == code or c in twins or not same(r) or (c in found and found[c][0] <= r["shelf"]):
                continue
            d = promos.Deal.from_row(r)
            if d.plausible(r["shelf"]):
                found[c] = (r["shelf"], d, r["shelf_name"])
    base = products.info(db, list(found))
    out = []
    for c, (shelf, d, name) in found.items():
        b = base.get(c) or {}
        if promos.fits_size(d.description, b.get("base_qty"), b.get("base_kind")):
            out.append({"item_code": c, "name": b.get("name") or products.clean_name(name, chain), "size": b.get("size") or "",
                        "brand": b.get("brand") or "", "weighted": False, "min": shelf, "unit_price": round(d.unit_price(shelf), 2)})
    return sorted(out, key=lambda x: (x["min"], x["name"]))[:60]


def watch(codes: list[str], city_names: list[str], chains: list[str] | None) -> dict[str, dict]:
    """Price range + best current deal in the area for products kept in "my products"."""
    db, cities = open_db(), open_cities()
    info = area_stores(db, cities, city_names, chains)
    codes = [c.lstrip("0") for c in codes if c and c.isdigit()]
    if not info or not codes:
        return {}
    prices = _area_prices(db, codes, set(info))
    deals = promos.load(db, codes, set(info))
    sizes = products.info(db, codes)
    for key in list(deals):  # deals whose description names other package sizes
        b = sizes.get(key[2]) or {}
        deals[key] = [d for d in deals[key] if promos.fits_size(d.description, b.get("base_qty"), b.get("base_kind"))]
    out = {}
    for c in codes:
        p = prices.get(c)
        if p:
            deal = _best_area_deal(deals, c, p["by_store"])
            # a deal that costs more per unit than the regular price somewhere else is not worth showing
            if deal and deal["unit"] >= p["min"] - 0.005:
                deal = None
            out[c] = {"min": p["min"], "max": p["max"], "stores": p["stores"], "deal": deal, "chains": sorted(p["chains"])}
    return out


def search(query: str, city_names: list[str], chains: list[str] | None, limit: int = 15) -> list[dict]:
    return suggest(query, city_names, chains, limit)


def product_info(codes: list[str]) -> dict[str, dict]:
    return products.info(open_db(), [c.lstrip("0") for c in codes if c.isdigit()])


def _money(x: float) -> str:
    return f"₪{x:.2f}".replace(".00", "")


def _deal_dict(d) -> dict:
    """Structured tags built from the deal's numbers (the chains' own descriptions are often cut off)."""
    if d.second_unit:
        price = f"השני ב-{_money(d.total_price)}"
    elif d.free:
        price = f"{d.total_price:g}+{d.min_qty - d.total_price:g}"
    elif d.weighted:
        price = f"{_money(d.total_price / d.min_qty)} לק״ג"
    elif d.min_qty == 1:
        price = f"ב-{_money(d.total_price)}"
    else:
        price = f"{d.min_qty:g} ב-{_money(d.total_price)}"
    tags = [price]
    limit = d.limit
    if limit:
        tags.append(f"מוגבל ל-{limit:g}" + (" ק״ג" if d.weighted else ""))
    if d.min_purchase:
        tags.append(f"בקנייה מעל ₪{d.min_purchase}")
    if d.club:
        tags.append("מועדון")
    end = ""
    if len(d.ends) >= 10:
        y, m, day = d.ends[:10].split("-")
        end = f"{day}/{m}/{y[2:]}"
    return {"text": d.description, "ends": d.ends[:10], "label": d.label(), "club": d.club,
            "price": price, "tags": tags, "until": end}


def _upsell(m: Match) -> dict | None:
    """A "buy more" deal anywhere in the area ("2 ב-30" in two chains) that is cheaper per unit
    than the best price for the quantity on the list. Shown as a hint, not applied."""
    qty = m.item.qty
    best_now = min(o.cost(qty) / qty for o in m.offers.values())
    found: dict[str, tuple] = {}  # deal description -> (unit, deal, chains)
    for (chain, _), o in m.offers.items():
        for d in o.deals:
            if d.weighted or d.min_purchase or not (qty < d.min_qty <= qty + 4) or not d.plausible(o.price):
                continue
            unit = (d.cost(d.min_qty, o.price) or 0) / d.min_qty
            if 0 < unit < best_now - 0.01:
                key = f"{d.min_qty:g}|{d.total_price:g}|{d.second_unit}"
                u, dd, chains = found.get(key, (unit, d, set()))
                chains.add(CHAINS[chain].NAME)
                found[key] = (u, dd, chains)
    if not found:
        return None
    unit, d, chains = min(found.values(), key=lambda x: x[0])
    return {**_deal_dict(d), "unit": round(unit, 2), "min_qty": d.min_qty, "chains": sorted(chains),
            "now_unit": round(best_now, 2)}


def _outside_tips(db: DB, cities: Cities, city_names: list[str], chains: list[str], found: list[Match],
                  use_promos: bool, include_club: bool) -> dict[int, dict]:
    """Same product cheaper in a chain the user did NOT select (same cities): index in found -> tip."""
    others = [k for k in CHAINS if k not in chains and not getattr(CHAINS[k], "needs_password", False)]
    if not others:
        return {}
    oinfo = area_stores(db, cities, city_names, others)
    if not oinfo:
        return {}
    ostores = set(oinfo)
    pairs = []
    for i, m in enumerate(found):
        if m.mode not in ("barcode", "alts"):  # only exact products can be compared across chains
            continue
        m2 = match(db, ListItem(m.item.raw, m.item.query, m.item.qty, m.item.barcode or m.item_code, m.item.alts), ostores)
        if m2.offers:
            pairs.append((i, m, m2))
    if use_promos:
        promos.attach(db, [m2 for _, _, m2 in pairs], ostores, include_club)
    tips = {}
    for i, m, m2 in pairs:
        qty = m.item.qty
        inside = min(o.cost(qty) for o in m.offers.values())
        key, o = min(m2.offers.items(), key=lambda kv: kv[1].cost(qty))
        cost, deal = o.best(qty)
        if cost < inside - max(0.5, 0.03 * inside):
            tips[i] = {"kind": "price", "chain": CHAINS[key[0]].NAME, "store": store_label(key, oinfo),
                       "total": cost, "inside": round(inside, 2), "qty": qty,
                       "deal": _deal_dict(deal) if deal else None}
            continue
        best = None  # a multi-buy deal there that is cheaper per unit than anything in the selected chains
        for k2, o2 in m2.offers.items():
            for d in o2.deals:
                if d.weighted or d.min_purchase or not (qty < d.min_qty <= qty + 4) or not d.plausible(o2.price):
                    continue
                unit = (d.cost(d.min_qty, o2.price) or 0) / d.min_qty
                if 0 < unit < inside / qty - 0.01 and (best is None or unit < best[0]):
                    best = (unit, d, k2)
        if best:
            unit, d, k2 = best
            tips[i] = {"kind": "multi", "chain": CHAINS[k2[0]].NAME, "store": store_label(k2, oinfo),
                       "unit": round(unit, 2), "inside_unit": round(inside / qty, 2), "deal": _deal_dict(d)}
    return tips


def _option(m: Match, store, base: dict) -> dict:
    o, qty = m.offers[store], m.item.qty
    cost, deal = o.best(qty)
    b = base.get(o.item_code) or {}
    return {"key": f"{store[0]}:{store[1]}", "chain": CHAINS[store[0]].NAME, "price": round(cost, 2),
            "regular": round(o.price * qty, 2), "deal": _deal_dict(deal) if deal else None, "item_code": o.item_code,
            "unit": None if m.mode == "produce" else products.unit_price(cost / qty, b.get("base_qty"), b.get("base_kind"))}


def _ref(m: Match) -> str:
    """How the UI points at a list line (barcode, or the text for products by name)."""
    return m.item.barcode or m.item.raw


def _plan_dict(plan: Plan, found: list[Match], info: dict, names: dict, tips: dict | None = None,
               subs: dict | None = None, miss_subs: dict | None = None) -> dict:
    stores = []
    bought = {found[i].offers[s].item_code for i in plan.assignment for s in plan.stores if s in found[i].offers}
    base = products.info(open_db(), [c for c in bought if c])
    for store in plan.stores:
        items = []
        for i in [i for i, s in plan.assignment.items() if s == store]:
            o, qty = found[i].offers[store], found[i].item.qty
            cost, deal = o.best(qty)
            hint = None if deal else o.hint(qty)
            upsell = _upsell(found[i])
            items.append({
                # the product actually bought (a substitute or a by-name match may differ from the list item)
                "raw": ((names.get(found[i].item_code) or {}).get("name") or found[i].item.raw or found[i].label)
                       if o.item_code == found[i].item_code else products.clean_name(o.name, store[0]),
                "qty": qty,
                "item_code": o.item_code,
                "unit_price": o.price,
                "regular": round(o.price * qty, 2),
                "price": cost,
                "deal": _deal_dict(deal) if deal else None,
                "hint": _deal_dict(hint) if hint and not upsell else None,
                "upsell": upsell,
                "outside": (tips or {}).get(i),
                "cheaper": (subs or {}).get(i, []),
                "pin": found[i].item.barcode or "",
                "optional": found[i].item.optional,
                "ref": _ref(found[i]),
                "unit": None if found[i].mode == "produce" else products.unit_price(
                    cost / qty, (base.get(o.item_code) or {}).get("base_qty"), (base.get(o.item_code) or {}).get("base_kind")),
                # the same product in every store of the plan (its own included), to move it by hand
                "options": [_option(found[i], s, base) for s in plan.stores if s in found[i].offers]
                           if len(plan.stores) > 1 else [],
            })
        stores.append({
            "key": f"{store[0]}:{store[1]}",
            "label": store_label(store, info),
            "chain": CHAINS[store[0]].NAME,
            "subtotal": round(sum(it["price"] for it in items), 2),
            "items": items,
        })
    return {"total": plan.total, "stores": stores,
            "promo_savings": round(sum(it["regular"] - it["price"] for s in stores for it in s["items"]), 2),
            "missing": [found[i].item.raw or found[i].label for i in plan.missing if not found[i].item.optional],
            "missing_items": [_missing_row(found[i], names, (miss_subs or {}).get(i))
                              for i in plan.missing if not found[i].item.optional],
            # "not essential" products the plan's stores don't sell: simply skipped
            "optional_missing": [_missing_row(found[i], names) for i in plan.missing if found[i].item.optional]}


def _missing_row(m: Match, names: dict, subs: list | None = None) -> dict:
    """A product the store doesn't carry, with its cheapest price elsewhere in the area."""
    best = min(m.offers.items(), key=lambda kv: kv[1].cost(m.item.qty))
    return {"raw": (names.get(m.item_code) or {}).get("name") or m.item.raw or m.label,
            "qty": m.item.qty, "item_code": m.item_code or "",
            "price": round(best[1].cost(m.item.qty), 2), "chain": CHAINS[best[0][0]].NAME,
            "chains_n": len({key[0] for key in m.offers}),
            "subs": subs or [], "pin": m.item.barcode or ""}


def _fav_alt(rec: Plan | None, singles: list[Plan], found: list, favorites: list[str], pinfo: dict) -> dict | None:
    """The favourite chain is cheaper but lacks a few products, so the optimizer passed it over:
    offer it as a choice ("at Osher Ad you'd pay ₪18 less, but there's no Bamba")."""
    if not rec:
        return None
    for chain in [c for c in favorites if c in CHAINS]:
        if {k[0] for k in rec.stores} == {chain}:
            return None  # the recommendation is already that chain only
        cands = [p for p in singles if p.stores and p.stores[0][0] == chain and p.assignment]
        if not cands:
            continue
        need = lambda p: [i for i in p.missing if not found[i].item.optional]
        p = min(cands, key=lambda p: (len(need(p)), p.total))
        both = [i for i in p.assignment if i in rec.assignment]
        cost = lambda plan: sum(found[i].offers[plan.assignment[i]].cost(found[i].item.qty) for i in both)
        saving = round(cost(rec) - cost(p), 2)
        if saving < MIN_STORE_SAVING or len(need(p)) > max(3, len(found) // 4):
            continue
        name = lambda i: (pinfo.get(found[i].item_code) or {}).get("name") or found[i].item.raw or found[i].label
        return {"chain": CHAINS[chain].NAME, "key": chain, "saving": saving,
                "missing_items": [name(i) for i in need(p)], "_plan": p}
    return None


def compute_plan(list_text: str, city_names: list[str], chains: list[str] | None, max_stores: int = 2,
                 use_promos: bool = True, include_club: bool = False, favorites: list[str] | None = None,
                 exclude: list[str] | None = None, moves: dict[str, str] | None = None) -> dict:
    db, cities = open_db(), open_cities()
    info = area_stores(db, cities, city_names, chains)
    # "what if": chains she can't get to this time, left out of this calculation only
    excluded = [CHAINS[c].NAME for c in dict.fromkeys(exclude or []) if c in CHAINS]
    for k in [k for k in info if k[0] in set(exclude or [])]:
        del info[k]
    if not info:
        raise UserError("אין סניפים עם מחירים באזור. צריך לעדכן מחירים קודם.")
    items = parse_list(list_text)
    if not items:
        raise UserError("רשימת הקניות ריקה")
    # fruit and vegetables: bought wherever is handy, so they are not part of the price comparison –
    # they come back as their own section at the bottom of the list
    is_veg = lambda it: (it.cat or categories.categorize(it.raw)) == "produce"
    veg = [{"raw": it.raw, "qty": it.qty, "item_code": it.barcode or ""} for it in items if is_veg(it)]
    items = [it for it in items if not is_veg(it)]
    stores = set(info)
    matches = [match(db, it, stores) for it in items]
    found = [m for m in matches if m.offers]
    if use_promos:
        promos.attach(db, found, stores, include_club)
    tips = _outside_tips(db, cities, city_names, check_chains(chains), found, use_promos, include_club)
    # cheaper products of the same kind (per 100 g / 100 ml / unit) in the selected chains
    subs: dict[int, list] = {}
    for i, m in enumerate(found):
        if m.mode in ("barcode", "alts") and m.item_code:
            got = substitutes.find(db, m.item_code, lambda codes: _area_prices(db, codes, stores),
                                   exclude={m.item_code, *m.item.alts},
                                   paid=min(o.cost(m.item.qty) for o in m.offers.values()) / m.item.qty)
            if got:
                subs[i] = got
    for i, ss in subs.items():
        for x in ss:
            x["chains"] = list(x["chains"])

    pinfo = products.info(db, [m.item_code for m in matches if m.item_code])
    match_rows = []
    for m in matches:
        p = pinfo.get(m.item_code, {})
        row = {"raw": p.get("name") or m.item.raw or m.label, "qty": m.item.qty, "mode": m.mode,
               "label": p.get("name") or m.label, "brand": p.get("brand", ""), "size": p.get("size", ""),
               "item_code": m.item_code, "pinned": bool(m.item.barcode), "alts": len(m.item.alts)}
        if m.offers:
            prices = sorted(o.price for o in m.offers.values())
            row.update(min=prices[0], max=prices[-1], stores=len(m.offers),
                       promo_stores=sum(1 for o in m.offers.values() if o.best(m.item.qty)[1] or o.hint(m.item.qty)),
                       upsell=_upsell(m) if use_promos else None)
        match_rows.append(row)

    pref = {c: i for i, c in enumerate(favorites or []) if c in CHAINS}  # favourite chains break price ties
    # rank single stores by how cheap they really are per product: a missing product is counted at its
    # median price in the area, so a store neither gains nor loses from what it doesn't carry
    # single stores: ranked by price only – how much more than the cheapest in the area they charge for
    # the products they do carry. A store must carry at least half the list to be a "one store" option.
    ref = ref_prices(found)
    low = {i: min(o.cost(m.item.qty) for o in m.offers.values()) for i, m in enumerate(found)}
    evaluated = [evaluate((s,), found, pref) for s in stores]
    # "not essential" products don't rank stores: only what she needs counts
    need = {i for i, m in enumerate(found) if not m.item.optional} or set(range(len(found)))
    index = lambda p: (sum(found[i].offers[p.assignment[i]].cost(found[i].item.qty) for i in p.assignment if i in need)
                       / (sum(low[i] for i in p.assignment if i in need) or 1))
    half = len(need) / 2
    singles = sorted(evaluated, key=lambda p: (sum(1 for i in p.assignment if i in need) < half, round(index(p), 4),
                                               sum(1 for i in p.missing if i in need), -fav_score(p, pref)))
    plans = best_plans(matches, max_stores, limit=1, pref=pref) if found else []
    single = singles[0] if singles and found else None
    split = plans[0] if plans and len(plans[0].stores) > 1 else None
    if plans and len(plans[0].stores) == 1:
        # one store is best overall (missing products cost a trip): recommend that one, not just the
        # store that is cheapest per product – it may lack much of the list
        single = plans[0]
    # products moved by hand to another store of the split: {item ref: "chain:store_id"}
    moved = 0
    if split and moves:
        refs = {_ref(m): i for i, m in enumerate(found)}
        want = {}
        for line, key in moves.items():
            chain_key, _, sid = key.partition(":")
            if line in refs and sid.isdigit():
                want[refs[line]] = (chain_key, int(sid))
        split = apply_moves(split, found, want)
        moved = sum(1 for i, st in want.items() if split.assignment.get(i) == st)
    savings, savings_vs = None, None
    if single and split:
        # same products only: what the split costs vs. the best single store, on what both have
        have = [i for i in split.assignment if i in single.assignment]
        cost = lambda plan: sum(found[i].offers[plan.assignment[i]].cost(found[i].item.qty) for i in have)
        savings = round(cost(single) - cost(split), 2)
        savings_vs = store_label(single.stores[0], info)
        if len(have) < len(found):
            savings_vs += f" (על {len(have)} המוצרים שיש בשניהם)"

    fav_stores = {k for k in info if k[0] in set(favorites or [])}

    def missing_subs(plan: Plan) -> dict:
        """For products the plan's stores don't carry: similar products sold in these stores,
        or else in her favourite chains (in_plan tells which)."""
        out = {}
        here = {CHAINS[k[0]].NAME for k in plan.stores}
        for i in plan.missing:
            m = found[i]
            if m.item_code and not m.item.optional:
                got = substitutes.find(db, m.item_code, lambda cs: _area_prices(db, cs, set(plan.stores) | fav_stores),
                                       limit=6, exclude={m.item_code, *m.item.alts}, any_price=True)
                for x in got:
                    x["chains"] = list(x["chains"])
                    x["in_plan"] = bool(here & set(x["chains"]))
                got.sort(key=lambda x: not x["in_plan"])  # stable: cheapest first within each group
                if got[:3]:
                    out[i] = got[:3]
        return out

    fav_alt = _fav_alt(split or single, evaluated, found, favorites or [], pinfo) if found else None
    if fav_alt:
        p = fav_alt.pop("_plan")
        fav_alt["plan"] = _plan_dict(p, found, info, pinfo, tips, subs, missing_subs(p))
    fetched = sorted(filter(None, (db.fetched_at(*k) for k in stores)))
    return {
        "fav_alt": fav_alt,
        "produce": veg,
        "store_count": len(stores),
        "prices_from": fetched[0] if fetched else None,
        "matches": match_rows,
        "single": _plan_dict(single, found, info, pinfo, tips, subs, missing_subs(single)) if single else None,
        "split": _plan_dict(split, found, info, pinfo, tips, subs, missing_subs(split)) if split else None,
        "savings": savings,
        "savings_vs": savings_vs,
        "max_stores": max_stores,
        "use_promos": use_promos,
        "excluded": excluded,
        "moved": moved,
        "ranking": [
            {"label": store_label(p.stores[0], info), "total": p.total, "missing": len(p.missing),
             "missing_value": round(sum(ref[i] for i in p.missing), 2),
             "above_cheapest": round((index(p) - 1) * 100), "few": len(p.assignment) < half,
             "missing_items": [(pinfo.get(found[i].item_code) or {}).get("name") or found[i].item.raw or found[i].label
                               for i in p.missing]}
            for p in singles[:10] if p.stores
        ],
    }


# ---------- promotions browser: every active deal in chosen branches, newest first ----------
def promo_stores(city: str, chain: str) -> list[dict]:
    db, cities = open_db(), open_cities()
    info = area_stores(db, cities, [city], [chain])
    return [{"store_id": k[1], "name": s["name"], "address": s["address"]}
            for k, s in sorted(info.items(), key=lambda kv: kv[1]["name"])]


def _ddmm(ts: str) -> str:
    return f"{ts[8:10]}/{ts[5:7]}" if len(ts) >= 10 else ""


_PROMO_CACHE: dict[tuple, tuple[tuple, list]] = {}
_PROMO_LOCK = threading.Lock()


def _cached_promos(key: tuple, make: Callable[[], list]) -> list:
    """Kept until new prices arrive or the hour changes (deals start and end on the hour), for the last few
    choices. One at a time: opening the page while it is being prepared waits for it instead of starting over."""
    version = (prices_version(open_db()), datetime.now().strftime("%Y-%m-%d %H"))
    with _PROMO_LOCK:
        hit = _PROMO_CACHE.pop(key, None)
        if not hit or hit[0] != version:
            hit = (version, make())
        _PROMO_CACHE[key] = hit  # last = most recent
        while len(_PROMO_CACHE) > 3:
            _PROMO_CACHE.pop(next(iter(_PROMO_CACHE)))
    return hit[1]


def prices_version(db: DB) -> tuple:
    row = db.conn.execute("SELECT value FROM meta WHERE key = 'products_built'").fetchone()
    return (row[0] if row else "", db.conn.execute("SELECT max(fetched_at) FROM promo_fetches").fetchone()[0])
PROMO_SORTS = ("smart", "new", "discount", "ending", "price")


def _smart_score(p: dict) -> float:
    """"מומלצים": worth it and new. Discount (capped), cheapest in the area, freshness (up to two
    weeks); a deal that is cheaper elsewhere in the area, or not a real deal, sinks."""
    its = [it for it in p["items"] if not it["weighted"]]
    best = any(it.get("best") for it in its)
    compared = [it for it in its if "better" in it or it.get("best")]
    worse = bool(compared) and all(it.get("better") for it in compared)
    fake = any(it.get("real") is False for it in its)
    try:
        age = (datetime.now() - datetime.fromisoformat(p["_starts"][:19])).days
    except (ValueError, TypeError):
        age = 14
    fresh = max(0, 14 - age)
    return min(p["discount"] or 0, 60) + (20 if best else 0) + 1.5 * fresh - (45 if worse else 0) - (25 if fake else 0)


def browse_promos(chain: str, store_ids: list[int], query: str = "", offset: int = 0, limit: int = 30,
                  include_club: bool = True, area_cities: list[str] | None = None,
                  area_chains: list[str] | None = None, sort: str = "smart", cat: str = "",
                  best_only: bool = False, mine: list[str] | None = None) -> dict:
    """Active deals in chosen branches, filtered and sorted. The full list (with the area price
    comparison, needed for the "cheapest in the area" filter) is cached for a few minutes, so
    changing filters or loading more is instant."""
    check_chains([chain])
    store_ids = sorted({int(s) for s in store_ids})[:20]
    if not store_ids:
        return {"total": 0, "promos": [], "cats": {}}
    key = (chain, tuple(store_ids), include_club, tuple(area_cities or []), tuple(area_chains or []))
    rows = _cached_promos(key, lambda: _all_promos(chain, store_ids, include_club, area_cities, area_chains))
    toks = [stem(t) for t in tokens(query)] if query.strip() else []
    mine_set = {c.lstrip("0") for c in mine or [] if c}
    out = []
    for p in rows:
        if toks and not all(t in p["_hay"] for t in toks):
            continue
        items = p["items"]
        if mine_set:
            if not mine_set & p["_codes"]:
                continue
            items = [it for it in items if it["item_code"] in mine_set] or items  # only her products
        if best_only:
            items = [it for it in items if it.get("best")]
            if not items:
                continue
        out.append({**p, "items": items, "others": [it for it in p["items"] if it not in items]}
                   if items is not p["items"] else p)  # others: hidden by the filter, same deal
    cats: dict[str, int] = {}  # categories present before the category filter, for the chips
    for p in out:
        cats[p["cat"]] = cats.get(p["cat"], 0) + 1
    if cat:
        out = [p for p in out if p["cat"] == cat]
    if sort == "smart":
        out.sort(key=_smart_score, reverse=True)
    elif sort == "discount":
        out.sort(key=lambda p: -(p["discount"] or 0))
    elif sort == "ending":
        out.sort(key=lambda p: p["_ends"] or "9999")
    elif sort == "price":
        out.sort(key=lambda p: p["min_price"] if p["min_price"] is not None else 1e9)
    # "new" is the cached order
    page = [{k: v for k, v in p.items() if not k.startswith("_")} for p in out[offset:offset + limit]]
    _bigger_packs(open_db(), page, chain, store_ids)
    return {"total": len(out), "promos": page, "cats": cats, "history_days": history_days(open_db()),
            "real_min_days": REAL_MIN_DAYS}


def _all_promos(chain: str, store_ids: list[int], include_club: bool, area_cities: list[str] | None,
                area_chains: list[str] | None) -> list[dict]:
    db = open_db()
    db.conn.executescript(promos.SCHEMA + "CREATE INDEX IF NOT EXISTS promos_store ON promos (chain, store_id);")
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    q = ",".join("?" * len(store_ids))
    groups: dict[str, dict] = {}
    twins = {r[0] for r in db.conn.execute("SELECT short FROM code_alias WHERE chain = ?", (chain,))}
    for r in db.conn.execute(
            f"SELECT * FROM promos WHERE chain = ? AND store_id IN ({q}) AND (starts = '' OR starts <= ?) "
            f"AND (ends = '' OR ends >= ?)", (chain, *store_ids, now, now)):
        if promos.unsure(r["description"]) or r["item_code"] in twins:
            continue
        if r["club"] and not include_club:
            continue
        g = groups.setdefault(r["promo_id"] or r["description"], {"row": r, "stores": set(), "codes": set()})
        g["stores"].add(r["store_id"])
        g["codes"].add(r["item_code"])
    # names and shelf prices of all promo items in these branches (one query)
    shelf: dict[str, tuple] = {}
    for r in db.conn.execute(f"SELECT item_code, name, price FROM prices WHERE chain = ? AND store_id IN ({q})",
                             (chain, *store_ids)):
        old = shelf.get(r["item_code"])
        if not old or r["price"] < old[1]:
            shelf[r["item_code"]] = (r["name"], r["price"])
    names = products.info(db, list({c for g in groups.values() for c in g["codes"] if c in shelf}))
    new_since = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
    out = []
    for g in groups.values():
        r = g["row"]
        codes = [c for c in g["codes"] if c in shelf]
        if not codes:
            continue
        item_names = {c: (names.get(c) or {}).get("name") or products.clean_name(shelf[c][0], chain) for c in codes}
        d = promos.Deal.from_row(r)
        dd = _deal_dict(d)
        weighted = bool(r["is_weighted"])
        items = []
        for c in sorted(codes, key=lambda c: shelf[c][1])[:24]:
            before = shelf[c][1]
            after = round(d.unit_price(before), 2) if d.plausible(before) else None
            base = names.get(c) or {}
            items.append({"item_code": c, "name": item_names[c], "before": before, "after": after, "weighted": weighted,
                          "qty": 2 if d.second_unit else max(1, int(d.min_qty)) if not d.weighted else 1,
                          "unit": None if weighted else products.unit_price(after if after is not None else before,
                                                                             base.get("base_qty"), base.get("base_kind"))})
        cuts = [1 - it["after"] / it["before"] for it in items if it["after"] is not None and it["before"]]
        prices = [it["after"] for it in items if it["after"] is not None]
        starts = r["starts"] or ""
        out.append({"description": d.description, "price": dd["price"], "tags": dd["tags"][1:],
                    "starts": _ddmm(starts), "until": dd["until"], "club": d.club,
                    "new": bool(starts) and starts[:10] >= new_since,
                    "stores": sorted(g["stores"]), "items": items, "more": max(0, len(codes) - 24),
                    "discount": round(max(cuts) * 100) if cuts else None,
                    "min_price": min(prices) if prices else None,
                    "cat": next((c for c in (categories.categorize(x, weighted) for x in
                                             [it["name"] for it in items[:5]] + [d.description]) if c != "other"), "other"),
                    "_starts": starts, "_ends": r["ends"] or "", "_codes": set(codes),
                    "_hay": normalize(r["description"] + " " + " ".join(item_names.values()))})
    out.sort(key=lambda p: p["_starts"], reverse=True)
    if area_cities:
        _compare_in_area(db, out, chain, area_cities, area_chains, include_club)
    _check_real(db, out, chain, store_ids)
    return out


def _bigger_packs(db, page: list, chain: str, store_ids: list[int]) -> None:
    """A deal on a small pack can still cost more per 100 g than another size of the same product
    (deal or not) in the same branches: it["pack"] = that size."""
    items = [it for p in page for it in p["items"] if it.get("unit") and "pack" not in it]
    if not items:
        return
    sizes = substitutes.other_sizes(db, list({it["item_code"] for it in items}))
    cand = list({r["item_code"] for rs in sizes.values() for r in rs})
    if not cand:
        return
    qs, qc = ",".join("?" * len(store_ids)), ",".join("?" * len(cand))
    shelf: dict[str, float] = {}
    for r in db.conn.execute(f"SELECT item_code, price FROM prices WHERE chain = ? AND store_id IN ({qs}) "
                             f"AND item_code IN ({qc})", (chain, *store_ids, *cand)):
        shelf[r[0]] = min(shelf.get(r[0], r[1]), r[1])
    # deals on those other sizes count too
    deals = promos.load(db, [c for c in cand if c in shelf], {(chain, s) for s in store_ids}, True)
    for (_, _, code), ds in deals.items():
        for d in ds:
            if not d.weighted and d.plausible(shelf[code]):
                shelf[code] = min(shelf[code], round(d.unit_price(shelf[code]), 2))
    for it in items:
        best = None
        for r in sizes.get(it["item_code"], []):
            if r["item_code"] not in shelf:
                continue
            u = products.unit_price(shelf[r["item_code"]], r["base_qty"], r["base_kind"])
            if u and u["value"] <= it["unit"]["value"] * 0.95 and (best is None or u["value"] < best["unit"]["value"]):
                best = {"item_code": r["item_code"], "name": products.display_name(r["name"]), "size": r["size"],
                        "price": shelf[r["item_code"]], "unit": u}
        it["pack"] = best


REAL_DAYS = 30      # a deal is real if it beats every regular price of the last 30 days
REAL_MIN_DAYS = 7   # judge only after a week of saved prices


def history_days(db) -> int:
    start = db.history_start()
    return (datetime.now() - datetime.strptime(start, "%Y-%m-%d")).days if start else 0


def _check_real(db, page: list, chain: str, store_ids: list[int]) -> None:
    """"מבצע אמיתי": is the deal price lower than the regular shelf price was lately in these
    branches? Chains sometimes raise the shelf price just before a deal."""
    if history_days(db) < REAL_MIN_DAYS:
        return
    since = (datetime.now() - timedelta(days=REAL_DAYS)).strftime("%Y-%m-%d")
    items = [it for p in page for it in p["items"] if it["after"] is not None and not it["weighted"]]
    hist = db.history(chain, store_ids, list({it["item_code"] for it in items}), since)
    low: dict[str, tuple] = {}
    for (_, code), h in hist.items():
        for day, price in h:
            if code not in low or price < low[code][1]:
                low[code] = (max(day, since), price)
    for it in items:
        if it["item_code"] not in low:
            continue
        day, price = low[it["item_code"]]
        it["real"] = it["after"] < price - 0.005
        if not it["real"]:
            it["low"] = {"price": price, "day": _ddmm(day)}


def _compare_in_area(db, page: list, chain: str, city_names: list[str], chains: list[str] | None,
                     include_club: bool) -> None:
    """Is this deal really the cheapest? For each promo item: the best price per unit for the same
    quantity anywhere in the user's area (selected cities and chains, deals included)."""
    items = [it for p in page for it in p["items"] if not it["weighted"] and len(it["item_code"]) >= 8]
    if not items:
        return
    info = area_stores(db, open_cities(), city_names, chains)
    codes = list({it["item_code"] for it in items})
    shelf: dict[str, dict] = {}
    order = {k: i for i, k in enumerate(info)}
    for c, s, code, price in _area_rows(db, codes, info):
        shelf.setdefault(code, {})[(c, s)] = price
    deals = promos.load(db, codes, set(info), include_club)
    done: dict[tuple, tuple | None] = {}  # the same product often appears in several deals
    for it in items:
        qty, code = it["qty"], it["item_code"]
        if (code, qty) not in done:
            best = None
            for key, price in sorted(shelf.get(code, {}).items(), key=lambda kv: order[kv[0]]):
                unit = price
                for d in deals.get((*key, code), ()):
                    c = d.cost(qty, price)
                    if c is not None and c / qty < unit:
                        unit = c / qty
                if best is None or unit < best[0] - 0.005:
                    best = (unit, key)
            done[(code, qty)] = best
        best = done[(code, qty)]
        mine = it["after"] if it["after"] is not None else it["before"]
        if best is None:
            continue
        if best[0] < mine - 0.05 and best[1][0] != chain:
            it["better"] = {"chain": CHAINS[best[1][0]].NAME, "store": info[best[1]]["name"],
                            "unit": round(best[0], 2)}
        elif best[0] >= mine - 0.05:
            it["best"] = True


def price_compare(codes: list[str], qty: float, city_names: list[str], selected: list[str] | None,
                  include_club: bool = False) -> list[dict]:
    """One product (with its substitutes) in every chain in the area: the cheapest branch of each chain,
    deals included, cheapest chain first. Chains not selected in the settings are included and marked."""
    db = open_db()
    codes = [c for c in dict.fromkeys(c.strip().lstrip("0") for c in codes) if c][:10]
    if not codes:
        return []
    info = area_stores(db, open_cities(), city_names, None)
    deals = promos.load(db, codes, set(info), include_club)
    names = products.info(db, codes)
    for key in list(deals):
        b = names.get(key[2]) or {}
        deals[key] = [d for d in deals[key] if promos.fits_size(d.description, b.get("base_qty"), b.get("base_kind"))]
    q = ",".join("?" * len(codes))
    best: dict[str, dict] = {}
    for r in db.conn.execute(f"SELECT chain, store_id, item_code, price FROM prices WHERE item_code IN ({q})", codes):
        key = (r["chain"], r["store_id"])
        if key not in info:
            continue
        options = [(r["price"] * qty, None)] + [(c, d) for d in deals.get((*key, r["item_code"]), [])
                                                if (c := d.cost(qty, r["price"])) is not None]
        cost, deal = min(options, key=lambda x: x[0])
        old = best.get(r["chain"])
        if old is None or cost < old["cost"] - 0.005:
            best[r["chain"]] = {"chain": CHAINS[r["chain"]].NAME, "store": info[key]["name"],
                                "address": info[key]["address"], "cost": round(cost, 2),
                                "shelf": r["price"], "deal": _deal_dict(deal) if deal else None,
                                "product": (names.get(r["item_code"]) or {}).get("name", ""),
                                "selected": selected is None or r["chain"] in selected}
    return sorted(best.values(), key=lambda x: x["cost"])


def alt_queries(code: str, name: str) -> list[str]:
    db = open_db()
    products.ensure(db)
    return substitutes.search_queries(db, code.lstrip("0"), name)


PRICEY = 1.25       # "pricier here": at least 25% above the cheapest branch in the area…
PRICEY_MIN = 2.0    # …and at least ₪2 more, so cheap items don't warn over a few agorot


def _unit_deal(d, shelf: float) -> float | None:
    """What one unit costs with this deal when buying enough for it (None if it doesn't really apply)."""
    if d.min_purchase or not d.plausible(shelf):
        return None
    return d.unit_price(shelf)


def store_prices(chain: str, store_id: int, items: list[dict], city_names: list[str],
                 include_club: bool = False, favorites: list[str] | None = None,
                 chains: list[str] | None = None) -> dict[str, dict]:
    """Prices in the branch she is standing in, for her list (or one scanned product), next to the
    cheapest branch in the area. Comparisons are per unit (a deal counts at its own price per unit);
    "cost" is for the quantity on the list. items: [{"code", "qty"}]."""
    db = open_db()
    want: dict[str, float] = {}
    for it in items:
        c = str(it.get("code") or "").strip().lstrip("0")
        if c.isdigit():
            want[c] = max(want.get(c, 0), float(it.get("qty") or 1))
    if not want:
        return {}
    here = (chain, int(store_id))
    info = area_stores(db, open_cities(), city_names, None)
    stores = set(info) | {here}
    pinfo = products.info(db, list(want))
    deals = promos.load(db, list(want), stores, include_club)
    for key in list(deals):  # deals whose description names other package sizes
        b = pinfo.get(key[2]) or {}
        deals[key] = [d for d in deals[key] if promos.fits_size(d.description, b.get("base_qty"), b.get("base_kind"))]
    out: dict[str, dict] = {}
    best: dict[str, dict] = {}
    units: dict[str, list] = {}  # every area branch's price per unit: the usual price is their median
    by_chain: dict[str, dict] = {}  # code -> chain -> cheapest per unit in another branch: what she'd pay elsewhere
    codes = list(want)
    for i in range(0, len(codes), 500):
        chunk = codes[i:i + 500]
        q = ",".join("?" * len(chunk))
        for r in db.conn.execute(f"SELECT chain, store_id, item_code, price FROM prices WHERE item_code IN ({q})", chunk):
            key, code, shelf = (r["chain"], r["store_id"]), r["item_code"], r["price"]
            if key not in stores:
                continue
            ds = deals.get((*key, code), [])
            unit, deal = shelf, None
            for d in ds:
                u = _unit_deal(d, shelf)
                if u is not None and u < unit - 0.005:
                    unit, deal = u, d
            if key == here:
                qty = want[code]
                options = [(shelf * qty, None)] + [(c, d) for d in ds if (c := d.cost(qty, shelf)) is not None]
                cost = min(options, key=lambda x: x[0])[0]
                b = pinfo.get(code) or {}
                out[code] = {"shelf": shelf, "unit_best": round(unit, 2), "cost": round(cost, 2), "qty": qty,
                             "deal": {**_deal_dict(deal), "min_qty": deal.min_qty,
                                      "total": round(deal.total_price * (shelf if deal.free else 1), 2),
                                      "second": deal.second_unit} if deal else None,
                             "per100": products.unit_price(unit, b.get("base_qty"), b.get("base_kind"))}
            if key in info:
                units.setdefault(code, []).append(unit)
            if key in info and key[0] != here[0]:  # other chains: another branch of this one costs about the same
                cb = by_chain.setdefault(code, {})
                if key[0] not in cb or unit < cb[key[0]] - 0.005:
                    cb[key[0]] = round(unit, 2)
            if key in info and (code not in best or unit < best[code]["unit"] - 0.005):
                best[code] = {"unit": round(unit, 2), "chain": CHAINS[key[0]].NAME, "store": info[key]["name"],
                              "deal": _deal_dict(deal)["price"] if deal else None}
    for code in want:
        b = best.get(code)
        row = out.setdefault(code, {"shelf": None})   # shelf None: not sold in this branch
        if b:
            us = sorted(units.get(code, []))
            row["area"] = {**b, "typ": round(us[len(us) // 2], 2) if us else None, "n": len(us)}
            if row.get("shelf") is not None:
                diff = row["unit_best"] - b["unit"]
                row["pricey"] = row["unit_best"] >= b["unit"] * PRICEY and diff * max(row["qty"], 1) >= PRICEY_MIN
        # where she'd buy it otherwise: her favourite chain (unless she is in it), else the cheapest chosen chain
        cb = by_chain.get(code, {})
        us = sorted((u, c) for c, u in cb.items() if not chains or c in chains)
        if us and row.get("shelf") is not None:
            # the usual price: the middle one of her other chains, each counted once (Shufersal has ~30 branches)
            here_unit, (u, c) = row["unit_best"], us[0]
            row["usual"] = {"unit": round(statistics.median(x[0] for x in us), 2)}
            if here_unit - u >= 2 and here_unit - u >= here_unit * 0.1:  # worth knowing: much cheaper elsewhere
                row["usual"]["less"] = {"unit": u, "chain": CHAINS[c].NAME}
        for group in (favorites or [], chains or []):
            got = [(u, c) for c, u in cb.items() if c in group]
            if got:
                u, c = min(got)
                row["ref"] = {"unit": u, "chain": CHAINS[c].NAME, "fav": group is favorites}
                break
    return out
