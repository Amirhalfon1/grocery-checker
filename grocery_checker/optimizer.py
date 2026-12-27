from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from math import comb

from grocery_checker.matcher import Match

# Rules for the split (chosen by the user):
FAV_TOLERANCE = 0.05     # a favourite chain may cost up to 5% more per product and still get it
MIN_STORE_SAVING = 10.0  # each extra store in a split must save at least ₪10 on the whole basket
MISSING_ITEM = 5.0       # a product the plan's stores don't sell: bought on another trip, so it costs more than its price


@dataclass
class Plan:
    stores: tuple
    assignment: dict  # match index -> store key
    total: float
    missing: list  # match indices not available in the chosen stores


def _rank(store, pref: dict | None) -> int:
    """Favourite chains first (0, 1, …); others after them."""
    return (pref or {}).get(store[0], 99)


def fav_cost(cost: float, store, pref: dict | None) -> float:
    """A favourite chain's price as it counts when choosing: up to FAV_TOLERANCE more is still fine."""
    return cost / (1 + FAV_TOLERANCE) if _rank(store, pref) < 99 else cost


def fav_score(plan: Plan, pref: dict | None) -> float:
    """How much of the basket goes to favourite chains (higher = better); used only to break ties."""
    return sum(1 / (1 + _rank(s, pref)) for s in plan.assignment.values() if _rank(s, pref) < 99)


def evaluate(stores: tuple, matches: list[Match], pref: dict | None = None, lean: bool = False) -> Plan:
    """Each product goes to the cheapest of `stores` (equal price: the favourite chain; in the final
    plan, lean=True, the store where she buys the most, so equal prices never split the basket).
    lean=True: a favourite chain among the stores also gets products that cost at most
    FAV_TOLERANCE more there – she is going there anyway."""
    assignment, total, missing = {}, 0.0, []
    tied: dict[int, dict] = {}  # product -> {store: cost}, when several stores are equally good for it
    for i, m in enumerate(matches):
        options = [((fav_cost(c, s, pref) if lean else c), _rank(s, pref), c, s)
                   for s in stores if s in m.offers for c in [m.offers[s].cost(m.item.qty)]]
        if not options:
            missing.append(i)
            continue
        low, _, cost, store = min(options)
        if lean:
            same = {s: c for v, _, c, s in options if v < low + 0.005}
            if len(same) > 1:
                tied[i] = same
                continue
        assignment[i] = store
        total += cost
    # the same price in several of the stores: no reason to split, all of them go where she buys the most
    while tied:
        n = {s: sum(1 for x in assignment.values() if x == s) + sum(1 for t in tied.values() if s in t)
             for s in {s for t in tied.values() for s in t}}
        store = min(n, key=lambda s: (-n[s], _rank(s, pref), s))
        for i in [i for i, t in tied.items() if store in t]:
            assignment[i] = store
            total += tied.pop(i)[store]
    assignment = dict(sorted(assignment.items()))  # keep the order of the list
    used = tuple(s for s in stores if s in assignment.values())
    return Plan(used, assignment, round(total, 2), missing)


def ref_prices(found: list[Match]) -> dict[int, float]:
    """Median cost of each product in the area; a plan that lacks a product is charged this much,
    so not carrying something neither helps nor hurts – only prices decide."""
    out = {}
    for i, m in enumerate(found):
        costs = sorted(o.cost(m.item.qty) for o in m.offers.values())
        out[i] = costs[len(costs) // 2]
    return out


def comparable(plan: Plan, ref: dict[int, float]) -> float:
    return round(plan.total + sum(ref[i] for i in plan.missing), 2)


def score(plan: Plan, ref: dict[int, float]) -> float:
    """What a plan is ranked by: its prices, missing products at their median price, and
    MIN_STORE_SAVING for every store beyond the first – so an extra store has to save at least
    that much to be worth the trip. Missing products also cost a trip (and MISSING_ITEM each),
    so a split where everything is sold beats a cheap store that lacks a third of the list."""
    trips = max(0, len(plan.stores) - 1) + (1 if plan.missing else 0)  # missing products = one more trip
    return round(plan.total + sum(ref[i] + MISSING_ITEM for i in plan.missing) + MIN_STORE_SAVING * trips, 2)


_MAX_COMBOS = 30000


def _candidates(found: list[Match], stores: list, max_stores: int, pref: dict | None = None) -> list:
    """Keep the search small when there are many stores (4 cities x 28 chains = ~150 stores).

    A store is worth trying if it is among the cheapest for some item, or among the best
    single stores for the whole basket. Exhaustive search then runs over that short list.
    """
    def n_combos(n: int) -> int:
        return sum(comb(n, k) for k in range(1, max_stores + 1))

    if n_combos(len(stores)) <= _MAX_COMBOS:
        return stores
    keep: set = set()
    for m in found:
        costs = sorted((o.cost(m.item.qty), _rank(s, pref), s) for s, o in m.offers.items())
        keep.update(s for _, _, s in costs[:2])
    single = {s: evaluate((s,), found, pref) for s in stores}
    ref = ref_prices(found)
    singles = sorted(stores, key=lambda s: (comparable(single[s], ref), _rank(s, pref)))
    for s in singles:
        if n_combos(len(keep) + 1) > _MAX_COMBOS and len(keep) >= max_stores:
            break
        keep.add(s)
    keep = sorted(keep)
    if n_combos(len(keep)) > _MAX_COMBOS:  # still too many: best single stores first
        keep = sorted(singles[: max(max_stores, 1)] + [s for s in singles if s in keep])
        keep = list(dict.fromkeys(keep))
        while n_combos(len(keep)) > _MAX_COMBOS:
            keep.pop()
    return keep


def best_plans(matches: list[Match], max_stores: int, limit: int = 3, pref: dict | None = None) -> list[Plan]:
    """Try every combination of up to `max_stores` (candidate) stores.

    Price decides (a missing product counts at its median area price); equal totals prefer fewer
    stores, then favourite chains.
    """
    found = [m for m in matches if m.offers]
    # the stores are chosen by the products she needs; "not essential" ones join only where they're sold
    need = [m for m in found if not m.item.optional] or found
    all_stores = sorted({s for m in need for s in m.offers})
    candidates = _candidates(need, all_stores, max_stores, pref)
    plans: dict[tuple, Plan] = {}
    for k in range(1, max_stores + 1):
        for combo in combinations(candidates, k):
            p = evaluate(combo, need, pref)
            old = plans.get(p.stores)
            if old is None or fav_score(p, pref) > fav_score(old, pref):
                plans[p.stores] = p
    ref = ref_prices(need)
    ranked = sorted(plans.values(), key=lambda p: (score(p, ref), len(p.missing), len(p.stores), -fav_score(p, pref)))
    # the stores are chosen by price; then products move to a favourite chain among them if it is close
    return [evaluate(p.stores, found, pref, lean=True) for p in ranked[:limit]]


def apply_moves(plan: Plan, found: list[Match], moves: dict[int, tuple]) -> Plan:
    """Products she moved by hand to another store of the plan ("I'm there anyway")."""
    assignment = dict(plan.assignment)
    for i, store in moves.items():
        if i in assignment and store in plan.stores and store in found[i].offers:
            assignment[i] = store
    total = sum(found[i].offers[s].cost(found[i].item.qty) for i, s in assignment.items())
    used = tuple(s for s in plan.stores if s in assignment.values())
    return Plan(used, assignment, round(total, 2), plan.missing)
