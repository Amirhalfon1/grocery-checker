"""Parsers for the price-transparency XML files (Stores / PriceFull).

Chains differ in tag casing (StoreId vs StoreID, Items vs items), so lookups are
case-insensitive.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Iterator

from grocery_checker.net import unpack


def _root(raw: bytes) -> ET.Element:
    data = unpack(raw)
    # Some files are UTF-16 without an XML declaration; expat handles the BOM.
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        data = data.decode("utf-16").encode("utf-8")
        if data.startswith(b"<?xml"):
            data = data.split(b"?>", 1)[1]
    elif data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    return ET.fromstring(data)


def _children(el: ET.Element) -> dict[str, str]:
    return {c.tag.lower(): (c.text or "").strip() for c in el}


def _iter_tag(root: ET.Element, tag: str) -> Iterator[ET.Element]:
    tag = tag.lower()
    for el in root.iter():
        if el.tag.lower() == tag:
            yield el


def _float(s: str) -> float | None:
    try:
        return float(s.replace(",", ""))
    except (ValueError, AttributeError):
        return None


def parse_stores(raw: bytes) -> list[dict]:
    stores = []
    for el in _iter_tag(_root(raw), "store"):
        c = _children(el)
        sid = c.get("storeid", "")
        if not sid.isdigit():
            continue
        stores.append(
            {
                "store_id": int(sid),
                "name": c.get("storename", ""),
                "address": c.get("address", ""),
                "city": c.get("city", ""),
            }
        )
    return stores


def iter_prices(raw: bytes) -> Iterator[dict]:
    for el in _iter_tag(_root(raw), "item"):
        c = _children(el)
        code, price = c.get("itemcode", ""), _float(c.get("itemprice", ""))
        if not code or price is None or price <= 0:
            continue
        yield {
            "item_code": code.lstrip("0") or code,
            "name": c.get("itemname", ""),
            "manufacturer": c.get("manufacturername") or c.get("manufacturename", ""),
            "price": price,
            "is_weighted": c.get("biswighted", c.get("bisweighted", "0")) == "1",
            "quantity": _float(c.get("quantity", "")),
            "unit_qty": c.get("unitqty", ""),
        }
