from __future__ import annotations

import argparse
import sys
from pathlib import Path

from grocery_checker import service
from grocery_checker.chains import DEFAULT_CHAINS


def _chains(arg: str | None) -> list[str] | None:
    return arg.split(",") if arg else None


def cmd_update(args) -> None:
    service.run_update(args.city, _chains(args.chains), print, args.force, args.max_age_hours)


def cmd_search(args) -> None:
    results = service.search(args.query, args.city, _chains(args.chains), args.limit)
    if not results:
        print("לא נמצאו מוצרים.")
    for r in results:
        code = f"@{r['item_code']}" if r["item_code"] else "(לפי שם)"
        extra = " · ".join(x for x in (r["brand"], r["size"]) if x)
        print(f"{code}  {r['name']}  [{extra}]  |  {r['min']:.2f}-{r['max']:.2f} ₪  |  "
              f"{r['stores']} סניפים: {', '.join(r['chains'])}")


def _qty(q: float) -> str:
    return f" ×{q:g}" if q != 1 else ""


def cmd_plan(args) -> None:
    res = service.compute_plan(Path(args.list).read_text(encoding="utf-8"), args.city,
                               _chains(args.chains), args.max_stores)
    print(f"\n=== התאמת מוצרים ({res['store_count']} סניפים באזור) ===")
    for m in res["matches"]:
        if m["mode"] == "none":
            print(f"  ✗ {m['raw']}{_qty(m['qty'])}: לא נמצא")
            continue
        tag = {
            "barcode": f"@{m['item_code']} {m['label']}",
            "produce": "ירקות/פירות לפי ק\"ג (הזול ביותר בכל סניף)",
            "alts": f"{m['label']} + {m['alts']} תחליפים (הזול מביניהם בכל סניף)",
        }.get(m["mode"], "~ התאמה לפי שם (מוצרים שונים בכל רשת, כדאי לבדוק)")
        print(f"  • {m['raw']}{_qty(m['qty'])} → {tag}  |  {m['min']:.2f}-{m['max']:.2f} ₪ ב-{m['stores']} סניפים")

    def show(plan, title):
        print(f"\n=== {title}: {plan['total']:.2f} ₪ ===")
        for s in plan["stores"]:
            print(f"  {s['label']}  —  {s['subtotal']:.2f} ₪")
            for it in s["items"]:
                deal = f"  🏷️ {it['deal']['label']} (במקום {it['regular']:.2f})" if it["deal"] else ""
                print(f"      {it['raw']}{_qty(it['qty'])}: {it['product']}  {it['price']:.2f} ₪{deal}")
        if plan["missing"]:
            print("  חסרים בסל הזה: " + ", ".join(plan["missing"]))

    if res["single"]:
        show(res["single"], "הסופר הזול ביותר (קנייה במקום אחד)")
    if res["split"]:
        show(res["split"], f"הסל המפוצל הזול ביותר (עד {args.max_stores} סופרים)")
        if res["savings"] is not None:
            print(f"\n  חיסכון מול סופר אחד: {res['savings']:.2f} ₪")
    else:
        print("\nפיצול בין סופרים לא חוסך כאן; הסופר האחד הוא הכי זול.")

    print("\n=== הסופרים הזולים לסל המלא ===")
    for r in res["ranking"][:5]:
        miss = f"  (חסרים {r['missing']})" if r["missing"] else ""
        print(f"  {r['total']:8.2f} ₪  {r['label']}{miss}")
    print("\nהערה: כולל מבצעים לכלל הלקוחות (בלי מבצעי מועדון וקופונים).")


def cmd_serve(args) -> None:
    from grocery_checker.web import serve
    serve(args.port, open_browser=not args.no_browser, lan=args.lan)


def cmd_merge_local(args) -> None:
    from grocery_checker import sync
    sync.merge(service.DATA / "prices.db", Path(args.file))


def cmd_geocode(args) -> None:
    from grocery_checker import geo
    geo.geocode_area(args.city or service.DEFAULT_CITIES, retry=args.retry)


def main() -> None:
    ap = argparse.ArgumentParser(prog="grocery_checker", description="רשימת קניות זולה לפי קבצי שקיפות מחירים")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--city", action="append", required=True, help="עיר (אפשר כמה פעמים)")
        p.add_argument("--chains", help=f"רשימת רשתות מופרדת בפסיקים. ברירת מחדל: {','.join(DEFAULT_CHAINS)}")

    p = sub.add_parser("update", help="הורדת מחירים עדכניים לסניפים באזור")
    common(p)
    p.add_argument("--max-age-hours", type=float, default=12)
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("plan", help="חישוב הסל הזול")
    common(p)
    p.add_argument("list", help="קובץ רשימת קניות")
    p.add_argument("--max-stores", type=int, default=2)

    p = sub.add_parser("search", help="חיפוש מוצר (לבחירת ברקוד)")
    common(p)
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)

    p = sub.add_parser("serve", help="ממשק ווב מקומי")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--lan", action="store_true", help="גישה גם מהטלפון ברשת הביתית")

    p = sub.add_parser("merge-local", help="(GitHub) מיזוג הרשתות שהמחשב הוריד")
    p.add_argument("file")

    p = sub.add_parser("geocode", help="איתור מיקום הסניפים (OpenStreetMap), פעם אחת")
    p.add_argument("--city", action="append", help="עיר (ברירת מחדל: ארבע ערי האזור)")
    p.add_argument("--retry", action="store_true", help="לנסות שוב סניפים שלא נמצאו")

    args = ap.parse_args()
    try:
        {"update": cmd_update, "plan": cmd_plan, "search": cmd_search, "serve": cmd_serve,
         "merge-local": cmd_merge_local, "geocode": cmd_geocode}[args.cmd](args)
    except service.UserError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
