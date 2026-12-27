"""Local web UI: python -m grocery_checker serve  ->  http://127.0.0.1:8765"""
from __future__ import annotations

import errno
import hashlib
import hmac
import json
import os
import re
import socket
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from grocery_checker import airdrop, categories, cloud_store, geo, images, service, shop, sync, wording
from grocery_checker.chains import CHAINS, DEFAULT_CHAINS

STATIC = Path(__file__).resolve().parent / "static"
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
# on a server reachable from the internet: the whole app is behind a login.
# Each person has a password in an environment variable (set on the server, never in the code).
# "only" = the person sees only that simple page (and its list), not the household's list and cart.
USERS = {
    "dana": {"name": "דנה", "env": "PASS_DANA", "only": None},
    "amir": {"name": "אמיר", "env": "PASS_AMIR", "only": None, "man": True},
    "yael": {"name": "יעל", "env": "PASS_YAEL", "only": "ima"},
}
_PASSWORDS = {u: os.environ.get(v["env"], "") for u, v in USERS.items()}
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")  # the old shared password; still works until it's removed
AUTH_ON = bool(APP_PASSWORD or any(_PASSWORDS.values()))
_AUTH = hmac.new(APP_PASSWORD.encode(), b"grocery-checker-login", hashlib.sha256).hexdigest() if APP_PASSWORD else ""


def _user_token(user: str) -> str:
    """Cookie value for a person; changing their password signs everyone out of that account."""
    return user + "." + hmac.new(_PASSWORDS[user].encode(), b"gc-user:" + user.encode(), hashlib.sha256).hexdigest()


_LOGIN_HTML = """<!DOCTYPE html><html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>תוף מרקט · כניסה</title>
<link rel="icon" href="/icon.svg"><link rel="apple-touch-icon" href="/apple-touch-icon.png">
<style>body{font-family:system-ui,sans-serif;background:#f6f7f4;display:grid;place-items:center;min-height:90vh;margin:0}
form{background:#fff;padding:24px;border-radius:16px;box-shadow:0 2px 12px #0001;width:min(340px,92vw);box-sizing:border-box;text-align:center}
input,button{font:inherit;width:100%;box-sizing:border-box;padding:12px;margin-top:12px;border-radius:10px;border:1px solid #ccc}
.who{display:flex;gap:8px;margin-top:14px}.who label{flex:1}.who input{position:absolute;opacity:0;width:1px;margin:0}
.who span{display:block;padding:12px 4px;border:1px solid #ccc;border-radius:10px;font-weight:600;cursor:pointer}
.who input:checked+span{background:#e8f3ec;border-color:#2f7d4f;color:#1f5c38}
.who input:focus-visible+span{outline:2px solid #2f7d4f}
button{background:#2f7d4f;color:#fff;border:0;font-weight:700}.err{color:#b42318;margin-top:10px}</style></head>
<body><form method="post" action="/login"><img src="/icon.svg" alt="" width="56" height="56"><h2 style="margin:6px 0">תוף מרקט</h2>
<input type="hidden" name="next" value="{next}">{who}<input type="password" name="password" placeholder="סיסמה" autocomplete="current-password" required>
<button>כניסה</button>{err}</form></body></html>"""


class UpdateJob:
    def __init__(self):
        self.lock = threading.Lock()
        self.lines: list[str] = []
        self.running = False

    def start(self, cities: list[str], chains: list[str] | None, force: bool, max_age_hours: float = 12) -> bool:
        with self.lock:
            if self.running:
                return False
            self.running, self.lines = True, []
        threading.Thread(target=self._run, args=(cities, chains, force, max_age_hours), daemon=True).start()
        return True

    def _run(self, cities, chains, force, max_age_hours):
        try:
            service.run_update(cities, chains, self.lines.append, force=force, max_age_hours=max_age_hours)
            if not cloud_store.PRICES_URL and set(service.check_chains(chains)) & set(sync.LOCAL_CHAINS):
                sync.push_local(service.DATA / "prices.db", cities, self.lines.append)
        except Exception as e:  # surface any failure in the UI log
            self.lines.append(f"✗ שגיאה: {e}")
        finally:
            self.running = False


JOB = UpdateJob()

# separate simple pages for someone else (own list, fixed stores): /ima
PROFILES = {
    "ima": {"title": "הקניות של אמא", "place": "חצי חינם · הלחי 16, ראשון לציון",
            "cities": ["ראשון לציון"], "chains": ["hazi_hinam"],
            "screens": {"veg": [("hazi_hinam", 207)], "shop": [("hazi_hinam", 205)]},
            "list": "list_ima.txt"},
}


def _profile(body_or_query: dict) -> dict | None:
    return PROFILES.get(str(body_or_query.get("profile") or ""))


def _list_file(prof: dict | None) -> Path:
    return service.DATA / prof["list"] if prof else service.LIST_FILE
AREA_FILE = service.DATA / "auto_area.json"
CART_FILE = service.DATA / "cart.json"  # the basket she's shopping with and what she already took (all devices)


def _save_list(prof: dict | None, text: str) -> None:
    f = _list_file(prof)
    if not f.exists():  # never replace a saved list with an empty page's list before reading it
        cloud_store.pull([f])
        if f.exists() and not text.strip():
            return
    if not f.exists() or f.read_text(encoding="utf-8") != text:
        f.write_text(text, encoding="utf-8")
        cloud_store.push(f)


def remember_area(cities: list[str], chains: list[str] | None) -> None:
    """The area last used in the UI: the daily update downloads prices for it."""
    if cities:
        try:
            new = json.dumps({"cities": cities, "chains": chains}, ensure_ascii=False)
            if not AREA_FILE.exists() or AREA_FILE.read_text(encoding="utf-8") != new:
                AREA_FILE.write_text(new, encoding="utf-8")
                cloud_store.push(AREA_FILE)
        except OSError:
            pass


def _daily_update() -> None:
    """While the server runs: refresh prices and deals once a day (this also builds the price history)."""
    time.sleep(60)
    while True:
        try:
            area = json.loads(AREA_FILE.read_text(encoding="utf-8")) if AREA_FILE.exists() else None
            if area and not JOB.running:
                stamps = [s["fetched_at"] for s in coverage(area["cities"], area["chains"]) if s["fetched_at"]]
                oldest = min(stamps) if stamps else None
                if not oldest or time.time() - time.mktime(time.strptime(oldest[:19], "%Y-%m-%dT%H:%M:%S")) > 20 * 3600:
                    print("עדכון מחירים יומי…", flush=True)
                    JOB.start(area["cities"], area["chains"], False)
        except Exception as e:  # never let the background loop die
            print(f"עדכון יומי נכשל: {e}", flush=True)
        time.sleep(600)


def _opened(cities: list[str], chains: list[str] | None) -> dict:
    """The app was opened: refresh the prices in the background. "stamp" changes when new ones are in."""
    if cloud_store.PRICES_URL:
        threading.Thread(target=cloud_store.refresh, args=(service.DATA / "prices.db",), daemon=True).start()
        return {"running": True, "stamp": cloud_store._stamp}
    stamps = [s["fetched_at"] or "" for s in coverage(cities, chains)] if cities else []
    old = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 6 * 3600))
    if stamps and min(stamps) < old and not JOB.running and time.time() - _opened.at > 6 * 3600:
        _opened.at = time.time()  # a branch that keeps failing doesn't restart the download on every visit
        JOB.start(cities, chains, False, 6)
    return _prices_stamp(cities, chains)


def _prices_stamp(cities: list[str], chains: list[str] | None) -> dict:
    if cloud_store.PRICES_URL:
        return {"running": cloud_store._checking.locked(), "stamp": cloud_store._stamp}
    if JOB.running:
        return {"running": True, "stamp": ""}
    return {"running": False, "stamp": max((s["fetched_at"] or "" for s in coverage(cities, chains)), default="")}


_opened.at = 0.0


def _prefetch_images() -> None:
    """Pictures for the stores of the simple pages (deals and list), fetched slowly in the background,
    so they show at once instead of loading one by one on her screen. Already-tried codes are skipped."""
    time.sleep(90)
    cache = service.DATA / "images"
    while True:
        try:
            db = service.open_db()
            stores = {s for p in PROFILES.values() for v in p["screens"].values() for s in v}
            codes: set[str] = set()
            for chain, sid in stores:
                codes |= {r[0] for r in db.conn.execute(
                    "SELECT DISTINCT item_code FROM promos WHERE chain=? AND store_id=?", (chain, sid))}
            for p in PROFILES.values():
                lf = _list_file(p)
                if lf.exists():
                    codes |= set(re.findall(r"@(\d{8,})", lf.read_text(encoding="utf-8")))
            have = {f.stem for f in cache.iterdir()} if cache.exists() else set()
            for code in sorted(c for c in codes if len(c) >= 8 and c not in have):
                images.get(cache, code)
                time.sleep(0.3)  # gentle on the image sites
        except Exception as e:  # never let the background loop die
            print(f"טעינת תמונות ברקע נכשלה: {e}", flush=True)
        time.sleep(6 * 3600)  # new deals: check again later


def coverage(cities: list[str], chains: list[str] | None) -> list[dict]:
    db, c = service.open_db(), service.open_cities()
    in_area, _ = service.city_filter(c, cities)
    out = []
    for chain in service.check_chains(chains):
        for s in db.stores(chain):
            if in_area(s):
                out.append({"chain": CHAINS[chain].NAME, "name": s["name"], "address": s["address"],
                            "fetched_at": db.fetched_at(chain, s["store_id"])})
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _local_only(self) -> bool:
        if AUTH_ON:  # internet server: the login replaces the local-only check
            return self._logged_in()
        host = (self.headers.get("Host") or "").split(":")[0]
        # *.ts.net = Tailscale (`tailscale serve` proxies the private tailnet name to 127.0.0.1)
        if host not in ALLOWED_HOSTS and not host.endswith(".ts.net"):
            self._send(403, b"forbidden", "text/plain")
            return False
        return True

    def _who(self) -> str | None:
        """The signed-in person ("" = the old shared password, full access; None = not signed in)."""
        if not AUTH_ON:
            return ""
        c = SimpleCookie(self.headers.get("Cookie") or "")
        if "gc_user" in c:
            user = c["gc_user"].value.partition(".")[0]
            if _PASSWORDS.get(user) and hmac.compare_digest(c["gc_user"].value, _user_token(user)):
                return user
        if _AUTH and "gc_auth" in c and hmac.compare_digest(c["gc_auth"].value, _AUTH):
            return ""
        return None

    def _only(self) -> str | None:
        """The one simple page this person may use, if they're limited to one."""
        who = self._who()
        return USERS[who]["only"] if who else None

    def _logged_in(self) -> bool:
        path = self.path.partition("?")[0]
        if path in ("/login", "/logout", "/manifest.webmanifest", "/icon.svg", "/apple-touch-icon.png",
                    "/apple-touch-icon-precomposed.png", "/icon-512.png"):
            return True
        if self._who() is not None:
            return True
        if path.startswith("/api/"):
            self._json({"error": "צריך להתחבר מחדש – יש לרענן את הדף"}, 401)
        else:
            self.send_response(303)
            self.send_header("Location", "/login?next=" + urllib.parse.quote(self.path))
            self.send_header("Content-Length", "0")
            self.end_headers()
        return False

    def _login_page(self, nxt: str = "/", err: str = "", user: str = "") -> None:
        nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"
        people = [u for u, p in _PASSWORDS.items() if p]
        if not user and len(people) == 1:
            user = people[0]
        who = ('<div class="who" role="radiogroup" aria-label="מי נכנס/ת?">' + "".join(
            f'<label><input type="radio" name="user" value="{u}" required{" checked" if u == user else ""}>'
            f'<span>{USERS[u]["name"]}</span></label>' for u in people) + "</div>") if people else ""
        html = _LOGIN_HTML.replace("{next}", nxt.replace('"', "&quot;").replace("<", "&lt;")).replace(
            "{who}", who).replace("{err}", f'<div class="err">{err}</div>' if err else "")
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

    def _login_post(self) -> None:
        form = urllib.parse.parse_qs(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 4096)).decode())
        nxt = (form.get("next") or ["/"])[0]
        nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"
        user = (form.get("user") or [""])[0]
        pw = (form.get("password") or [""])[0].encode()
        cookie = None
        if _PASSWORDS.get(user) and hmac.compare_digest(pw, _PASSWORDS[user].encode()):
            cookie = f"gc_user={_user_token(user)}"
            if USERS[user]["only"]:  # her own simple page, wherever the link pointed
                nxt = "/" + USERS[user]["only"]
        elif not user and APP_PASSWORD and hmac.compare_digest(pw, APP_PASSWORD.encode()):
            cookie = f"gc_auth={_AUTH}"
        if cookie:
            self.send_response(303)
            self.send_header("Set-Cookie", f"{cookie}; Max-Age=31536000; Path=/; HttpOnly; Secure; SameSite=Lax")
            self.send_header("Location", nxt)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            time.sleep(1)  # slows down guessing
            self._login_page(nxt, "סיסמה שגויה", user)

    def _logout(self) -> None:
        self.send_response(303)
        for name in ("gc_user", "gc_auth"):
            self.send_header("Set-Cookie", f"{name}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Lax")
        self.send_header("Location", "/login")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _page(self, profile_key: str | None) -> None:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        boot = ""
        if profile_key:
            p = PROFILES[profile_key]
            boot = "window.PROFILE = " + json.dumps(
                {"key": profile_key, "title": p["title"], "place": p["place"], "cities": p["cities"],
                 "chains": p["chains"], "screens": {k: [sid for _, sid in v] for k, v in p["screens"].items()}},
                ensure_ascii=False) + ";"
        who = self._who()
        if who:
            boot += "window.ME = " + json.dumps({"name": USERS[who]["name"]}, ensure_ascii=False) + ";"
            if USERS[who].get("man"):
                html = wording.for_man(html)
        if boot:
            html = html.replace("<script>\nconst $ =", f"<script>{boot}</script>\n<script>\nconst $ =", 1)
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

    def do_GET(self):
        if not self._local_only():
            return
        path, _, query = self.path.partition("?")
        if path == "/login":
            self._login_page(urllib.parse.parse_qs(query).get("next", ["/"])[0])
            return
        if path == "/logout":
            self._logout()
            return
        only = self._only()
        if path in ("/", "/index.html"):
            if only:  # someone limited to a simple page lands there
                self.send_response(303)
                self.send_header("Location", "/" + only)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._page(None)
        elif path.strip("/") in PROFILES and (not only or path.strip("/") == only):  # that profile's simple mode
            self._page(path.strip("/"))
        elif path == "/api/config":
            prof = PROFILES[only] if only else _profile(dict(x.partition("=")[::2] for x in query.split("&") if x))
            lf = _list_file(prof)
            if not lf.exists():  # on a server: the list may have reached the dataset after start-up
                cloud_store.pull([lf])
            self._json({
                "cities": service.DEFAULT_CITIES,
                "chains": [{"key": k, "name": v.NAME, "default": k in DEFAULT_CHAINS,
                            "needs_password": bool(getattr(v, "needs_password", False))} for k, v in CHAINS.items()],
                "cats": categories.CATS, "cat_rules": categories.RULES,
                "list_text": lf.read_text(encoding="utf-8") if lf.exists() else "",
            })
        elif path == "/api/cart" and only:
            self._json({})
        elif path == "/api/cart":
            if not CART_FILE.exists():
                cloud_store.pull([CART_FILE])
            self._send(200, CART_FILE.read_bytes() if CART_FILE.exists() else b"{}", "application/json; charset=utf-8")
        elif path.startswith("/api/image/"):
            code = path.rsplit("/", 1)[-1]
            data = (images.get_large if path.startswith("/api/image/large/") else images.get)(service.DATA / "images", code)
            if data:
                self.send_response(200)
                self.send_header("Content-Type", "image/png" if data[:3] == b"\x89PN" else "image/webp" if data[:4] == b"RIFF" else "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=2592000")
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.send_header("Cache-Control", "public, max-age=86400")
                self.send_header("Content-Length", "0")
                self.end_headers()
        elif self.path == "/manifest.webmanifest":
            self._send(200, (STATIC / "manifest.webmanifest").read_bytes(), "application/manifest+json")
        elif path == "/icon.svg":
            self._send(200, (STATIC / "icon.svg").read_bytes(), "image/svg+xml")
        elif path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/icon-512.png"):
            name = "icon-512.png" if path == "/icon-512.png" else "apple-touch-icon.png"
            self._send(200, (STATIC / name).read_bytes(), "image/png")
        elif self.path.startswith("/api/update/status"):
            self._json({"running": JOB.running, "lines": list(JOB.lines)})
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if not self._local_only():
            return
        if self.path == "/login":
            self._login_post()
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            cities, chains = body.get("cities") or [], body.get("chains") or None
            only = self._only()
            if only:  # limited to her simple page: always that page's list and stores
                body["profile"] = only
                if self.path in ("/api/cart", "/api/update", "/api/airdrop"):
                    self._json({"error": "לא זמין בחשבון הזה"}, 403)
                    return
            prof = _profile(body)
            if prof:  # fixed stores; one screen's store only when the request names it
                cities, chains = prof["cities"], prof["chains"]
                screens = prof["screens"]
                stores = screens.get(str(body.get("screen") or "")) or [s for v in screens.values() for s in v]
                service.ONLY_STORES.set(set(stores))
            else:
                service.ONLY_STORES.set(None)
            if self.path in ("/api/plan", "/api/update") and not prof:
                remember_area(cities, chains)
            if self.path == "/api/plan":
                text = body.get("text", "")
                result = service.compute_plan(text, cities, chains, int(body.get("max_stores", 2)),
                                              bool(body.get("promos", True)), bool(body.get("club", False)),
                                              body.get("favorites") or [], [str(x) for x in body.get("exclude") or []],
                                              {str(k): str(v) for k, v in (body.get("moves") or {}).items()})
                _save_list(prof, text)
                self._json(result)
            elif self.path == "/api/cart":
                data = json.dumps(body.get("cart") or {}, ensure_ascii=False).encode("utf-8")
                if not CART_FILE.exists() or CART_FILE.read_bytes() != data:
                    CART_FILE.write_bytes(data)
                    cloud_store.push(CART_FILE)
                self._json({"ok": True})
            elif self.path == "/api/list":
                _save_list(prof, body.get("text", ""))
                self._json({"ok": True})
            elif self.path == "/api/search":
                self._json(service.search(body.get("q", ""), cities, chains))
            elif self.path == "/api/suggest":
                self._json(service.suggest(body.get("q", ""), cities, chains, int(body.get("limit", 8)),
                                           bool(body.get("exact", False))))
            elif self.path == "/api/image/bad":
                images.mark_bad(service.DATA / "images", str(body.get("code", "")))
                self._json({"ok": True})
            elif self.path == "/api/airdrop":
                # only from the Mac itself: the AirDrop picker opens on this computer's screen
                # (the Mac may open the page by its own Wi-Fi address, e.g. http://192.168.x.x:8765)
                if self.client_address[0] not in ("127.0.0.1", "::1", _lan_ip()) or not airdrop.available():
                    self._json({"error": "AirDrop זמין רק מהמחשב עצמו (Mac)"}, 400)
                else:
                    airdrop.send_html(str(body.get("html", "")), service.DATA / "exports")
                    self._json({"ok": True})
            elif self.path == "/api/alt_query":
                self._json(service.alt_queries(str(body.get("code", "")), str(body.get("name", ""))))
            elif self.path == "/api/compare":
                self._json(service.price_compare([str(c) for c in body.get("codes") or []], float(body.get("qty", 1)),
                                                 cities, chains, bool(body.get("club", False))))
            elif self.path == "/api/near_stores":
                self._json(geo.near_stores(cities))
            elif self.path == "/api/store_prices":
                self._json(service.store_prices(str(body.get("chain", "")), int(body.get("store_id", 0)),
                                                body.get("items") or [], cities, bool(body.get("club", False)),
                                                [str(c) for c in body.get("favorites") or []], chains))
            elif self.path == "/api/promo_stores":
                self._json(service.promo_stores(str(body.get("city", "")), str(body.get("chain", ""))))
            elif self.path == "/api/promos":
                self._json(service.browse_promos(str(body.get("chain", "")), body.get("stores") or [],
                                                 str(body.get("q", "")), int(body.get("offset", 0)),
                                                 int(body.get("limit", 30)), bool(body.get("club", True)),
                                                 cities, chains, str(body.get("sort", "smart")), str(body.get("cat", "")),
                                                 bool(body.get("best", False)), [str(c) for c in body.get("mine") or []][:2000]))
            elif self.path == "/api/deal_items":
                self._json(service.deal_items(str(body.get("code", "")), str(body.get("chain", "")), str(body.get("price", "")), cities, chains,
                                              int(body.get("store_id") or 0)))
            elif self.path == "/api/cities":
                self._json(service.cities_status([str(c) for c in cities][:30]))
            elif self.path == "/api/shop_stores":
                self._json(shop.stores(cities))
            elif self.path == "/api/shop":
                self._json(shop.browse(str(body.get("chain", "")), int(body.get("store_id", 0)), str(body.get("q", "")), str(body.get("cat", "")),
                                       str(body.get("shelf", "")), bool(body.get("deal", False)), str(body.get("sort", "")),
                                       max(0, int(body.get("offset", 0))), 40, bool(body.get("club", False))))
            elif self.path == "/api/shelves":  # the kind of each product ("גבינות"), to find it in her library by kind
                self._json([shop.place(str(n))[1] for n in (body.get("names") or [])[:3000]])
            elif self.path == "/api/watch":
                self._json(service.watch(body.get("codes") or [], cities, chains))
            elif self.path == "/api/products":
                self._json(service.product_info(body.get("codes") or []))
            elif self.path == "/api/update":
                service.city_filter(service.open_cities(), cities)  # validate before starting
                if cloud_store.PRICES_URL:  # the chains refuse this server: prices come ready from GitHub
                    self._json({"cloud": True, **_opened(cities, chains)})
                    return
                self._json({"started": JOB.start(cities, chains, bool(body.get("force")))})
            elif self.path == "/api/prices-stamp":
                self._json(_prices_stamp(cities, chains))
            elif self.path == "/api/opened":
                self._json(_opened(cities, chains))
            elif self.path == "/api/coverage":
                self._json(coverage(cities, chains))
            else:
                self._send(404, b"not found", "text/plain")
        except service.UserError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            self._json({"error": f"שגיאה פנימית: {e}"}, 500)


def _is_our_server(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config", timeout=2) as r:
            return "chains" in json.loads(r.read())
    except Exception:
        return False


def _lan_ip() -> str | None:
    """Local network address (no packets are sent: UDP connect only picks a route)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def _reload_on_change(server) -> None:
    """Restart the process when a source file changes, so code updates apply without Ctrl+C."""
    import sys
    src = Path(__file__).resolve().parent
    def snapshot():
        return {f: f.stat().st_mtime for f in src.rglob("*.py")}
    before = snapshot()
    while True:
        time.sleep(2)
        if snapshot() != before:
            print("זוהה שינוי בקוד – מפעיל מחדש…", flush=True)
            server.server_close()
            os.execv(sys.executable, [sys.executable, "-m", "grocery_checker", *sys.argv[1:]])


def serve(port: int = 8765, open_browser: bool = True, lan: bool = False) -> None:
    bind = "0.0.0.0" if lan else "127.0.0.1"
    lan_ip = _lan_ip() if lan else None
    if lan:
        ALLOWED_HOSTS.update(filter(None, {lan_ip, socket.gethostname(), socket.gethostname().split(".")[0] + ".local"}))
    server = None
    for p in range(port, port + 10):
        try:
            server = ThreadingHTTPServer((bind, p), Handler)
            port = p
            break
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                raise
            if _is_our_server(p):
                url = f"http://127.0.0.1:{p}/"
                print(f"הממשק כבר פועל בכתובת {url} — פותח אותו בדפדפן.")
                if open_browser:
                    webbrowser.open(url)
                return
    if server is None:
        raise SystemExit(f"כל הפורטים {port}-{port + 9} תפוסים. נסו --port אחר.")
    url = f"http://127.0.0.1:{port}/"
    print(f"הממשק פועל בכתובת {url}  (Ctrl+C לעצירה)")
    if lan and lan_ip:
        print(f"מהטלפון (באותה רשת Wi-Fi): http://{lan_ip}:{port}/")
        print("שימו לב: כל מכשיר ברשת הביתית יכול לגשת לממשק בזמן שהוא פועל.")
    if open_browser and not os.environ.get("GC_RELOADED"):
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    if not os.environ.get("GC_RELOADED"):  # once per run, not again on code reloads
        cloud_store.pull([service.LIST_FILE, *(_list_file(p) for p in PROFILES.values()), AREA_FILE, CART_FILE])
        if cloud_store.PRICES_URL:  # before the port opens, so the first page already has prices
            cloud_store.fetch_prices(service.DATA / "prices.db")
        if AUTH_ON and not AREA_FILE.exists():  # a fresh server: start with the area of the simple pages
            remember_area([c for p in PROFILES.values() for c in p["cities"]], None)
    os.environ["GC_RELOADED"] = "1"
    threading.Thread(target=_reload_on_change, args=(server,), daemon=True).start()
    threading.Thread(target=service.warm_up, daemon=True).start()
    if cloud_store.PRICES_URL:  # small server: prices come ready from GitHub, nothing is downloaded from the chains here
        threading.Thread(target=cloud_store.prices_loop, args=(service.DATA / "prices.db",), daemon=True).start()
    else:
        threading.Thread(target=_daily_update, daemon=True).start()
        threading.Thread(target=_prefetch_images, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
