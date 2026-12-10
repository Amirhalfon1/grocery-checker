"""Israeli settlement codes (CBS / Lamas), from data.gov.il. Cached locally."""
from __future__ import annotations

import json
from pathlib import Path

from grocery_checker.net import fetch
from grocery_checker.text import normalize

_URL = "https://data.gov.il/api/3/action/datastore_search?resource_id=5c78e9fa-c2e2-4771-93ff-7f400a12f7ba&limit=5000"


def _norm_city(s: str) -> str:
    return normalize(s).replace(" ", "")


# Abbreviations chains use in store names/addresses when the City field is empty/0.
# Keys and values are compared after _norm_city (quotes, dashes and spaces removed).
ALIASES = {
    "ראשוןלציון": ["ראשלצ", "ראשון"],
    "תלאביביפו": ["תלאביב"],
    "פתחתקווה": ["פתחתקוה"],
    "בתים": ["בתים"],
}


class Cities:
    def __init__(self, cache: Path):
        if not cache.exists():
            data = json.loads(fetch(_URL))
            rows = {r["סמל_ישוב"].strip(): r["שם_ישוב"].strip() for r in data["result"]["records"]}
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        self.by_code: dict[str, str] = json.loads(cache.read_text(encoding="utf-8"))

    def resolve(self, name: str) -> tuple[set[str], str]:
        """Return (matching codes, canonical name) for a user-supplied city name."""
        want = _norm_city(name)
        exact = {c for c, n in self.by_code.items() if _norm_city(n) == want}
        if not exact:
            exact = {c for c, n in self.by_code.items() if _norm_city(n).startswith(want)}
        if not exact:
            raise SystemExit(f"עיר לא נמצאה: {name}")
        return exact, self.by_code[sorted(exact)[0]]

    def store_in_city(self, store, codes: set[str], city_name: str) -> bool:
        """Chains report City as a CBS code, as free text, or not at all (0 / empty).

        In the last case fall back to looking for the city name in the store's name/address.
        """
        sc = (store["city"] or "").strip()
        if sc.isdigit() and sc.strip("0"):
            return sc.lstrip("0") in {c.lstrip("0") for c in codes}
        want = _norm_city(city_name)
        if sc and not sc.isdigit():
            have = _norm_city(sc)
            return have.startswith(want) or want.startswith(have)
        text = _norm_city(f"{store['name']} {store['address']}")
        names = [want] + ALIASES.get(want, [])
        return any(len(n) >= 4 and n in text for n in names)

    def name_of(self, store_city: str) -> str:
        sc = store_city.strip()
        return self.by_code.get(sc.lstrip("0"), sc) if sc.isdigit() else sc
