"""Promotions (PromoFull files) and how they change the cost of buying N units.

All chains we use publish the same structure: Promotion -> Groups/Group -> PromotionItems/PromotionItem
with MinQty and DiscountedPrice. Checked against shelf prices (Dec 2026), for RewardType 1/2/3/10
DiscountedPrice is the *total* price for MinQty units ("2 ב-15" = MinQty 2, DiscountedPrice 15).
RewardType 0 lines are what must be bought for a gift or "1+1" deal, with the regular price.

"1+1" / "2+1" (the same products, the cheapest one free) are kept as reward_type "free":
min_qty = all the units together, total_price = how many of them are paid for (units, not shekels).

Exceptions handled:
- "השני ב-…" (second unit discounted): DiscountedPrice is the price of the second unit only.
- coupons and club-only promotions are excluded unless include_club is set (coupons always).
- sanity bounds: the promo unit price must be 10%–99% of the shelf price; MinQty < 1 for
  non-weighted items is a data artifact ("קיזוז אריזה" lines) and is ignored.
"""
from __future__ import annotations

import functools
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from typing import Iterator

from grocery_checker.net import unpack

SCHEMA = """
CREATE TABLE IF NOT EXISTS promos (
    chain TEXT, store_id INTEGER, item_code TEXT, promo_id TEXT, description TEXT,
    reward_type TEXT, min_qty REAL, total_price REAL, max_qty REAL, second_unit INTEGER,
    starts TEXT, ends TEXT, club INTEGER, is_weighted INTEGER
);
CREATE INDEX IF NOT EXISTS promos_item ON promos (item_code);
CREATE TABLE IF NOT EXISTS promo_fetches (chain TEXT, store_id INTEGER, fetched_at TEXT, PRIMARY KEY (chain, store_id));
"""

_SECOND_UNIT = re.compile(r"(השני|השניה|השנייה)\s*ב")
_MIN_PURCHASE = re.compile(r"(?:מעל|בקני[יה]* מעל|(?<![א-ת])מות)\s*(\d{2,4})")  # "בקנייה מעל 100" = basket condition
_LIMIT_RE = re.compile(r"מוג(?:בל)?['.]?\s*(?:ל\s*-?\s*)?(\d+(?:\.\d+)?)")  # "מוג 3", "מוגבל ל-2"
_SKIP_DESC = re.compile(r"קופון|קיזוז|הוכחת קניה|משלוח")
# not a price anyone can count on: a loyalty treat ("ציפר 5 שח"), an add-on to another product
# ("קונים … מוסיפים 29.90"), a basket condition whose amount was cut off ("2 ב20 בקניה מעל")
_UNSURE = re.compile(r"(?<![א-ת])צ['׳]?יפר(?![א-ת])|מוסיפים|בקני[יה]* מעל\s*$")
_GIFT = re.compile(r"מתנה")  # another product as a gift: not a price (unless it is a "1+1")
_FREE_WORDS = re.compile(r"מתנה|חינם|הזול")
_PLUS = re.compile(r"(?<![\d.])(\d)\s*ב?\s*\+\s*(\d)(?![\d.])")  # "1+1", "2+1"; also written backwards, "1+2"


def _f(s: str | None) -> float | None:
    try:
        return float((s or "").strip())
    except ValueError:
        return None


def _is_general_club(club: str) -> bool:
    club = (club or "").strip()
    return club == "" or club.startswith("0")


def _root(raw: bytes) -> ET.Element:
    data = unpack(raw)
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        data = data.decode("utf-16").encode("utf-8")
        if data.startswith(b"<?xml"):
            data = data.split(b"?>", 1)[1]
    return ET.fromstring(data.lstrip(b"\xef\xbb\xbf"))


def _child(el: ET.Element, name: str) -> str:
    name = name.lower()
    for c in el:
        if c.tag.lower() == name:
            return (c.text or "").strip()
    return ""


def _free_units(desc: str, rows: list[tuple]) -> tuple[int, int, set] | None:
    """A "1+1" / "2+1" deal: (units to buy, units free, products). rows: (code, reward type, min qty, price, rate).
    Chains list the products twice: to buy (type 0) and to get (free, or 100% off); or once, with all the units."""
    m = _PLUS.search(desc)
    if not m:
        return None
    nums = sorted(int(x) for x in m.groups())
    if nums[0] < 1:
        return None
    buy = [r for r in rows if r[1] == "0"]
    get = [r for r in rows if r[1] != "0" and (r[4] == 100 or r[3] == 0)]
    if not get:  # some files forget the free line; trust the words "2+1 מתנה" when the quantity to buy agrees
        if not _FREE_WORDS.search(desc):
            return None
        get = buy
    if not buy:  # one list only: its quantity must be the two numbers together
        return (nums[1], nums[0], {r[0] for r in get}) if all(r[2] == sum(nums) for r in get) else None
    need = {r[2] for r in buy}
    if len(need) != 1 or (n := need.pop()) not in nums:
        return None
    codes = {r[0] for r in buy} & {r[0] for r in get}  # a different product as the gift is not a discount
    return (int(n), nums[0] if n == nums[1] else nums[1], codes) if codes else None


def parse(raw: bytes) -> Iterator[dict]:
    for p in _root(raw).iter():
        if p.tag.lower() != "promotion":
            continue
        desc = _child(p, "PromotionDescription")
        if _child(p, "AdditionalIsCoupon") == "1" or _SKIP_DESC.search(desc):
            continue
        base = {
            "promo_id": _child(p, "PromotionID"),
            "description": " ".join(desc.split()),
            "starts": (_child(p, "PromotionStartDateTime") or _child(p, "PromotionStartDate"))[:19],
            "ends": (_child(p, "PromotionEndDateTime") or _child(p, "PromotionEndDate"))[:19],
            "club": 0 if _is_general_club(_child(p, "ClubID") or _child(p, "ClubId")) else 1,
            "second_unit": 1 if _SECOND_UNIT.search(desc) else 0,
        }
        lines = [it for it in p.iter() if it.tag.lower() in ("promotionitem", "item")]
        free = _free_units(desc, [(_child(it, "ItemCode").lstrip("0"), _child(it, "RewardType") or _child(p, "RewardType"),
                                   _f(_child(it, "MinQty") or _child(p, "MinQty")),
                                   _f(_child(it, "DiscountedPrice") or _child(p, "DiscountedPrice")),
                                   _f(_child(it, "DiscountRate") or _child(p, "DiscountRate"))) for it in lines])
        if free:
            buy, get, codes = free
            for code in sorted(c for c in codes if c):
                yield {**base, "item_code": code, "reward_type": "free", "min_qty": buy + get, "total_price": buy,
                       "max_qty": None, "second_unit": 0, "is_weighted": 0}
            continue
        if _GIFT.search(desc):
            continue
        for it in lines:
            code = _child(it, "ItemCode").lstrip("0")
            rt = _child(it, "RewardType") or _child(p, "RewardType")
            min_qty = _f(_child(it, "MinQty") or _child(p, "MinQty"))
            price = _f(_child(it, "DiscountedPrice") or _child(p, "DiscountedPrice"))
            if not code or rt in ("0", "6") or not price or price <= 0 or not min_qty or min_qty <= 0:
                continue
            yield {**base, "item_code": code, "reward_type": rt, "min_qty": min_qty, "total_price": price,
                   "max_qty": _f(_child(it, "MaxQty")), "is_weighted": 1 if _child(it, "bIsWeighted") == "1" else 0}


@dataclass
class Deal:
    description: str
    min_qty: float
    total_price: float
    max_qty: float | None
    second_unit: bool
    ends: str
    club: bool
    weighted: bool
    free: bool = False  # "1+1": min_qty units together, of which total_price units are paid for

    @classmethod
    def from_row(cls, r) -> "Deal":
        min_qty = r["min_qty"]
        if r["is_weighted"] and min_qty < 1:  # "0.01 ק״ג ב-5.90" = ₪5.90 per kg (sent as a per-kg price)
            min_qty = 1.0
        return cls(r["description"], min_qty, r["total_price"], r["max_qty"], bool(r["second_unit"]),
                   r["ends"], bool(r["club"]), bool(r["is_weighted"]), r["reward_type"] == "free")

    @functools.cached_property
    def min_purchase(self) -> int | None:
        m = _MIN_PURCHASE.search(self.description)
        return int(m.group(1)) if m else None

    @functools.cached_property
    def limit(self) -> float | None:
        """Max units (or kg) per purchase, from MaxQty or the description."""
        if self.max_qty and self.max_qty >= max(self.min_qty, 1):
            return self.max_qty
        m = _LIMIT_RE.search(self.description)
        return float(m.group(1)) if m else None

    def cost(self, qty: float, shelf: float) -> float | None:
        """Cost of qty units with this deal, or None if it does not apply / is implausible.

        Deals that need a minimum basket ("מעל 100") are not applied; they are only shown as hints.
        """
        if self.min_purchase:
            return None
        if self.second_unit:
            if qty < 2 or not (0.05 * shelf <= self.total_price < shelf):
                return None
            pairs = int(qty // 2)
            if self.limit and self.limit >= 2:
                pairs = min(pairs, int(self.limit // 2))
            return pairs * (shelf + self.total_price) + (qty - 2 * pairs) * shelf
        if self.free:
            bundles = int(qty // self.min_qty)
            if self.limit and self.limit >= self.min_qty:
                bundles = min(bundles, int(self.limit // self.min_qty))
            return (qty - bundles * (self.min_qty - self.total_price)) * shelf if bundles else None
        unit = self.total_price / self.min_qty
        if not (0.10 * shelf <= unit <= 0.99 * shelf) or qty < self.min_qty:
            return None
        if self.weighted or self.min_qty != int(self.min_qty):
            if not self.weighted and self.min_qty < 1:
                return None
            capped = min(qty, self.limit) if self.limit and self.limit >= self.min_qty else qty
            return capped * unit + (qty - capped) * shelf
        m = int(self.min_qty)
        bundles = int(qty // m)
        if self.limit and self.limit >= m:
            bundles = min(bundles, int(self.limit // m))
        return bundles * self.total_price + (qty - bundles * m) * shelf

    def unit_price(self, shelf: float) -> float:
        if self.second_unit:
            return (shelf + self.total_price) / 2
        if self.free:
            return shelf * self.total_price / self.min_qty
        return self.total_price / self.min_qty

    def plausible(self, shelf: float) -> bool:
        return 0.10 * shelf <= self.unit_price(shelf) <= 0.99 * shelf

    def label(self) -> str:
        end = self.ends[:10]
        try:
            end = datetime.fromisoformat(self.ends[:19]).strftime("%d/%m/%y")
        except ValueError:
            pass
        text = self.description
        if self.min_purchase and "₪" not in text:
            text += " ₪ (בתנאי קנייה)"
        return f"{text} (עד {end})" if end else text


def unsure(description: str) -> bool:
    return bool(_UNSURE.search(description or ""))


def load(db, codes: list[str], stores: set, include_club: bool = False) -> dict[tuple, list[Deal]]:
    """(chain, store_id, item_code) -> active deals."""
    db.conn.executescript(SCHEMA)
    if not codes:
        return {}
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    out: dict[tuple, list[Deal]] = {}
    codes = list(set(codes))
    if not stores:
        return {}
    area = [x for key in stores for x in key]
    in_area = ",".join(["(?,?)"] * len(stores))
    club = "" if include_club else " AND NOT coalesce(club, 0)"
    made: dict[tuple, Deal] = {}  # one deal covers many products and branches: build it once
    for i in range(0, len(codes), 500):
        chunk = codes[i:i + 500]
        q = ",".join("?" * len(chunk))
        for r in db.conn.execute(
            "SELECT chain, store_id, item_code, description, min_qty, total_price, max_qty, second_unit, ends, club, is_weighted, reward_type "
            f"FROM promos INDEXED BY promos_item WHERE item_code IN ({q}) AND (chain, store_id) IN (VALUES {in_area}) "
            f"AND (starts = '' OR starts <= ?) AND (ends = '' OR ends >= ?){club}",
            (*chunk, *area, now, now),
        ):
            if _UNSURE.search(r["description"] or ""):
                continue
            key = tuple(r)[3:]
            d = made.get(key)
            if d is None:
                d = made[key] = Deal.from_row(r)
            out.setdefault((r[0], r[1], r[2]), []).append(d)
    return out


def replace(db, chain: str, store_id: int, rows: list[dict]) -> None:
    db.conn.executescript(SCHEMA)
    cols = ("item_code", "promo_id", "description", "reward_type", "min_qty", "total_price", "max_qty",
            "second_unit", "starts", "ends", "club", "is_weighted")
    with db.conn:
        db.conn.execute("DELETE FROM promos WHERE chain = ? AND store_id = ?", (chain, store_id))
        db.conn.executemany(
            f"INSERT INTO promos (chain, store_id, {', '.join(cols)}) VALUES ({', '.join('?' * (len(cols) + 2))})",
            [(chain, store_id, *(r[c] for c in cols)) for r in rows])
        db.conn.execute("INSERT OR REPLACE INTO promo_fetches VALUES (?, ?, ?)",
                        (chain, store_id, datetime.now().isoformat(timespec="seconds")))


def is_fresh(db, chain: str, store_id: int, max_age) -> bool:
    db.conn.executescript(SCHEMA)
    row = db.conn.execute("SELECT fetched_at FROM promo_fetches WHERE chain = ? AND store_id = ?",
                          (chain, store_id)).fetchone()
    return bool(row) and datetime.now() - datetime.fromisoformat(row[0]) < max_age


def attach(db, matches, stores: set, include_club: bool = False) -> None:
    """Fill Offer.deals for every offer in the given matches."""
    codes = [o.item_code for m in matches for o in m.offers.values() if o.item_code]
    codes += [o.item_code for m in matches for opts in m.choices.values() for o in opts]
    deals = load(db, codes, stores, include_club)
    for m in matches:
        for key, o in m.offers.items():
            o.deals = deals.get((*key, o.item_code), [])
        for key, opts in m.choices.items():
            for o in opts:
                o.deals = deals.get((*key, o.item_code), [])
        if m.choices:
            m.choose()


_SIZE_UNITS = {"גר": "g", "גרם": "g", "ג'": "g", "ג׳": "g", "ק\"ג": "kg", "קג": "kg", "ק״ג": "kg",
               "מ\"ל": "ml", "מל": "ml", "מ״ל": "ml", "ליטר": "l", "ל'": "l"}
_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:(?:-|–|עד)\s*(\d+(?:\.\d+)?)\s*)?(" +
                      "|".join(sorted(map(re.escape, _SIZE_UNITS), key=len, reverse=True)) + r")(?![א-ת])")


def fits_size(description: str, base_qty: float | None, base_kind: str | None) -> bool:
    """False when the deal names package sizes and this product's size is not one of them
    ("שימורי ירקות 300-355 גר" attached to a 550 g can). Deals that name no size always fit."""
    if not base_qty or base_kind not in ("g", "ml"):
        return True
    ranges = []
    for lo, hi, unit in _SIZE_RE.findall(description or ""):
        u = _SIZE_UNITS[unit]
        mult = 1000 if u in ("kg", "l") else 1
        kind = "g" if u in ("g", "kg") else "ml"
        if kind == base_kind:
            ranges.append((float(lo) * mult, float(hi or lo) * mult))
    if not ranges:
        return True
    return any(lo * 0.9 <= base_qty <= hi * 1.1 for lo, hi in ranges)
