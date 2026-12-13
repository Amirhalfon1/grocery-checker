"""Branch locations, for "which store am I in?".

The price files give only a street address, so each branch is looked up once in OpenStreetMap
(Nominatim, at most one request a second) and the result is kept in data/store_geo.json, which is
committed with the code. Only branch addresses are sent; the shopper's own location never leaves the phone.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.parse
import urllib.request
from typing import Callable

from grocery_checker import service
from grocery_checker.chains import CHAINS

PATH = service.DATA / "store_geo.json"
_URL = "https://nominatim.openstreetmap.org/search"
_UA = "grocery-checker/1.0 (personal price comparison, non-commercial)"
_cache: tuple[float, dict] | None = None


def load() -> dict[str, list | None]:
    """"chain:store_id" -> [lat, lon], or None when the address could not be found."""
    global _cache
    try:
        mtime = PATH.stat().st_mtime
    except FileNotFoundError:
        return {}
    if _cache is None or _cache[0] != mtime:
        _cache = (mtime, json.loads(PATH.read_text(encoding="utf-8")))
    return _cache[1]


def _save(geo: dict) -> None:
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(geo.items())), ensure_ascii=False, indent=0), encoding="utf-8")
    tmp.replace(PATH)


def _query(params: dict) -> tuple[float, float] | None:
    url = _URL + "?" + urllib.parse.urlencode({**params, "format": "json", "limit": 1, "countrycodes": "il"})
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept-Language": "he"})
    with urllib.request.urlopen(req, timeout=20) as r:
        res = json.load(r)
    time.sleep(1.1)  # Nominatim usage policy: no more than one request a second
    return (float(res[0]["lat"]), float(res[0]["lon"])) if res else None


_CITY_NOISE = r'ראשל"?צ|ראשון לציון|נס[- ]ציונה|חולון|רחובות|ישראל|ק\.?\s*שר|דרומית ל\S+'


def _street(address: str, city: str) -> str:
    a = (address or "").strip()
    if not a or a.lower() == "unknown" or a.isdigit() or a == city:
        return ""
    a = re.sub(r"\bפינת\b.*$", "", a)
    a = re.sub(r"\((.*?)\)", "", a)
    a = re.sub(_CITY_NOISE, "", a)
    a = re.sub(r"^(רח['׳]?|רח|רחוב|שד['׳]?|שדרות)\s+", "", a.replace(",", " ").strip())
    a = re.sub(r"\s+", " ", a).strip(" -")
    m = re.match(r"^(\d+)\s+(.+)$", a)          # "65 זבוטינסקי" -> "זבוטינסקי 65"
    if m:
        a = f"{m.group(2)} {m.group(1)}"
    return a


def _variants(street: str) -> list[str]:
    """The street as written, the usual spellings (ז'בוטינסקי, ירושלים), and without the house number."""
    out = [street]
    fixed = street.replace("זבוטינסקי", "ז'בוטינסקי").replace("ירושליים", "ירושלים").replace("גורודסקי", "גורודצקי")
    if fixed != street:
        out.append(fixed)
    bare = re.sub(r"\s*\d+\s*$", "", fixed).strip()
    if bare and bare != fixed:
        out.append(bare)
    return out


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def geocode_area(city_names: list[str], log: Callable[[str], None] = print, retry: bool = False) -> None:
    """Look up every branch with prices in these cities that has no location yet (retry: also the ones
    that were not found last time)."""
    db, cities = service.open_db(), service.open_cities()
    geo = load().copy()
    for city in city_names:
        center = _query({"city": city})
        stores = service.area_stores(db, cities, [city], None)
        todo = [k for k in stores if not geo.get(f"{k[0]}:{k[1]}") and (retry or f"{k[0]}:{k[1]}" not in geo)]
        log(f"{city}: {len(todo)} סניפים לאיתור")
        for chain, sid in todo:
            s = stores[(chain, sid)]
            tries = []
            street = _street(s["address"], city)
            for v in _variants(street) if street else []:
                tries += [{"street": v, "city": city}, {"q": f"{v}, {city}"}]
            tries.append({"q": f"{CHAINS[chain].NAME} {s['name']}, {city}"})
            found = None
            for params in tries:
                try:
                    p = _query(params)
                except Exception as e:  # network trouble: leave it for the next run
                    log(f"  שגיאה: {e}")
                    p, found = None, "error"
                    break
                # a hit far from the city is a same-named street somewhere else
                if p and (center is None or km(p, center) <= 12):
                    found = p
                    break
            if found == "error":
                continue
            geo[f"{chain}:{sid}"] = [round(found[0], 6), round(found[1], 6)] if found else None
            log(f"  {'✓' if found else '✗'} {CHAINS[chain].NAME} {s['name']} | {s['address']}")
            _save(geo)
    log("סיום.")


def near_stores(city_names: list[str]) -> list[dict]:
    """All branches with prices in the area, with their location when known (the phone sorts by distance)."""
    db, cities = service.open_db(), service.open_cities()
    geo = load()
    out = []
    for (chain, sid), s in service.area_stores(db, cities, city_names, None).items():
        p = geo.get(f"{chain}:{sid}")
        out.append({"chain": chain, "chain_name": CHAINS[chain].NAME, "store_id": sid, "name": s["name"],
                    "address": "" if (s["address"] or "").lower() == "unknown" else s["address"],
                    "lat": p[0] if p else None, "lon": p[1] if p else None})
    return sorted(out, key=lambda x: (x["chain_name"], x["name"]))
