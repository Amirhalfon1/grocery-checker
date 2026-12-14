"""Turn free-text list items into per-store offers.

Strategy:
- `@barcode` in the line pins an exact product.
- Otherwise candidates are items whose normalized name contains every query token.
  Candidates are grouped by barcode, and the barcode sold in the most stores wins.
  The same barcode across chains is an exact apples-to-apples comparison.
- If the winning barcode is sold by a single chain while other chains also matched (typical
  for produce, eggs and bakery items, which use chain-internal codes), fall back to "by name": in each
  store take the cheapest item that starts with the first query word. That result is marked
  as approximate.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from grocery_checker.db import DB
from grocery_checker.text import normalize, stem, tokens

StoreKey = tuple  # (chain, store_id)

_QTY_RE = re.compile(r"\*\s*(\d+(?:\.\d+)?)\s*$")
_BARCODE_RE = re.compile(r"@(\d+)")


@dataclass
class ListItem:
    raw: str
    query: str
    qty: float = 1.0
    barcode: str | None = None
    alts: list = field(default_factory=list)  # substitutes: more barcodes, any of them is fine
    cat: str = ""  # category she chose by hand ("# cat:x" in the list file)
    optional: bool = False  # "# opt": nice to have – never decides which stores to go to


@dataclass
class Offer:
    price: float  # unit price (per item, or per kg for weighted items)
    name: str
    item_code: str
    deals: list = field(default_factory=list)  # promos.Deal, filled in by the service layer

    def best(self, qty: float):
        """(cost for qty units, the Deal used or None)."""
        best_cost, best_deal = self.price * qty, None
        for d in self.deals:
            c = d.cost(qty, self.price)
            if c is not None and c < best_cost - 0.005:
                best_cost, best_deal = c, d
        return round(best_cost, 2), best_deal

    def cost(self, qty: float) -> float:
        return self.best(qty)[0]

    def hint(self, qty: float):
        """A deal that would apply if more units were bought ("קני 2 ב-15")."""
        for d in self.deals:
            if not d.plausible(self.price):
                continue
            if d.min_purchase or (not d.weighted and qty < d.min_qty <= qty + 4):
                return d
        return None


@dataclass
class Match:
    item: ListItem
    mode: str  # "barcode" | "produce" | "name" | "none"
    label: str = ""
    item_code: str = ""
    offers: dict = field(default_factory=dict)  # StoreKey -> Offer
    choices: dict = field(default_factory=dict)  # StoreKey -> [Offer] when the item has substitutes

    def choose(self) -> None:
        """With substitutes, keep the cheapest (deals included) product per store."""
        for k, opts in self.choices.items():
            self.offers[k] = min(opts, key=lambda o: o.cost(self.item.qty))


def parse_list(text: str) -> list[ListItem]:
    items = []
    for line in text.splitlines():
        line, _, comment = line.partition("#")
        line = line.strip()
        cat = re.search(r"\bcat:(\w+)", comment)
        optional = bool(re.search(r"\bopt\b", comment))
        if not line or line.startswith("~"):  # "~" = kept in "my products", not in this shopping trip
            continue
        qty = 1.0
        m = _QTY_RE.search(line)
        if m:
            qty = float(m.group(1))
            line = line[: m.start()].strip()
        if line.isdigit() and len(line) >= 8:  # a bare barcode line
            line = "@" + line
        codes = list(dict.fromkeys(c.lstrip("0") for c in _BARCODE_RE.findall(line)))
        line = " ".join(_BARCODE_RE.sub(" ", line).split())
        items.append(ListItem(raw=line, query=line, qty=qty, barcode=codes[0] if codes else None, alts=codes[1:],
                              cat=cat.group(1) if cat else "", optional=optional))
    return items


def _rows_in_stores(db: DB, where: str, params: tuple, stores: set) -> list:
    rows = db.conn.execute(f"SELECT * FROM prices WHERE {where}", params).fetchall()
    return [r for r in rows if (r["chain"], r["store_id"]) in stores]


def candidates(db: DB, query: str, stores: set) -> dict[str, list]:
    toks = [stem(t) for t in tokens(query)]
    if not toks:
        return {}
    longest = max(toks, key=len)
    rows = _rows_in_stores(db, "name_norm LIKE ?", (f"%{longest}%",), stores)
    groups: dict[str, list] = defaultdict(list)
    for r in rows:
        if all(t in r["name_norm"] for t in toks):
            groups[r["item_code"]].append(r)
    return groups


def rank(groups: dict[str, list], query: str) -> list[tuple[str, list]]:
    toks = [stem(t) for t in tokens(query)]

    def key(kv):
        code, rows = kv
        # "עגבניות" should prefer tomatoes over "רוטב עגבניות": names that start with the
        # first query word come first, then wider availability, then shorter names.
        starts = any(r["name_norm"].startswith(toks[0]) for r in rows)
        extra_words = len(rows[0]["name_norm"].split()) - len(toks)
        prices = sorted(r["price"] for r in rows)
        return (not starts, -len(rows), extra_words, prices[len(prices) // 2])

    return sorted(groups.items(), key=key)


def _produce_offers(groups: dict[str, list], query: str) -> dict:
    """Short queries like "עגבניות" or "מלפפון" that match plain sold-by-weight items.

    Each chain uses its own internal codes for produce, so compare the cheapest
    per-kg item per store whose name starts with the query word and has at most
    one extra word (e.g. "עגבניה", "עגבניות חממה").
    """
    toks = [stem(t) for t in tokens(query)]
    if len(toks) > 2:
        return {}
    offers: dict = {}
    for code, rows in groups.items():
        for r in rows:
            words = r["name_norm"].split()
            if not r["is_weighted"] or not words[0].startswith(toks[0]) or len(words) > len(toks) + 1:
                continue
            k = (r["chain"], r["store_id"])
            if k not in offers or r["price"] < offers[k].price:
                offers[k] = Offer(r["price"], r["name"], code)
    return offers if len({k[0] for k in offers}) >= 2 else {}


def match(db: DB, item: ListItem, stores: set) -> Match:
    if item.barcode and item.alts:
        codes = [item.barcode, *item.alts]
        rows = _rows_in_stores(db, f"item_code IN ({','.join('?' * len(codes))})", tuple(codes), stores)
        if not rows:
            return Match(item, "none")
        m = Match(item, "alts", rows[0]["name"], item.barcode)
        for r in rows:
            m.choices.setdefault((r["chain"], r["store_id"]), []).append(Offer(r["price"], r["name"], r["item_code"]))
        m.choose()
        return m
    if item.barcode:
        rows = _rows_in_stores(db, "item_code = ?", (item.barcode,), stores)
        if not rows:
            return Match(item, "none")
        return Match(
            item, "barcode", rows[0]["name"], item.barcode,
            {(r["chain"], r["store_id"]): Offer(r["price"], r["name"], item.barcode) for r in rows},
        )

    groups = candidates(db, item.query, stores)
    if not groups:
        return Match(item, "none")

    produce = _produce_offers(groups, item.query)
    if produce:
        return Match(item, "produce", normalize(item.query), "", produce)
    best_code, best_rows = rank(groups, item.query)[0]
    chains_with_matches = {r["chain"] for rows in groups.values() for r in rows}
    best_chains = {r["chain"] for r in best_rows}

    # A barcode sold by 2+ chains (or by every chain that matched) gives an exact comparison.
    # Only fall back to name matching when the best product is chain-specific.
    if len(best_chains) >= 2 or best_chains == chains_with_matches:
        return Match(
            item, "barcode", best_rows[0]["name"], best_code,
            {(r["chain"], r["store_id"]): Offer(r["price"], r["name"], best_code) for r in best_rows},
        )

    # Approximate: cheapest per store among items that start with the first query word.
    first = stem(tokens(item.query)[0])
    weighted = bool(best_rows[0]["is_weighted"])
    offers: dict = {}
    for code, rows in groups.items():
        for r in rows:
            if not r["name_norm"].startswith(first) or bool(r["is_weighted"]) != weighted:
                continue
            k = (r["chain"], r["store_id"])
            if k not in offers or r["price"] < offers[k].price:
                offers[k] = Offer(r["price"], r["name"], code)
    if not offers:  # nothing passed the strict filter; keep the best barcode only
        offers = {(r["chain"], r["store_id"]): Offer(r["price"], r["name"], best_code) for r in best_rows}
    return Match(item, "name", normalize(item.query), "", offers)
