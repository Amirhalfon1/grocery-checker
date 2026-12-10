# grocery-checker

Finds the cheapest way to buy a shopping list, using the price files that Israeli chains
must publish under the Food Law (price transparency). Pure Python standard library; no dependencies.

Chains: אושר עד, ויקטורי, יוחננוף, חצי חינם, רמי לוי, סופר-פארם (default) + שופרסל, קרפור (`--chains`).

```bash
# Web UI (opens the browser at http://127.0.0.1:8765)
.venv/bin/python -m grocery_checker serve
# ...also reachable from a phone on the same Wi-Fi (prints the address; no login, anyone on the network can use it)
.venv/bin/python -m grocery_checker serve --lan

# 1. Download today's prices for stores in the area (cached 12h; repeat --city for several cities)
.venv/bin/python -m grocery_checker update --city "ראשון לציון"

# 2. Cheapest single store + cheapest split across up to N stores
.venv/bin/python -m grocery_checker plan shopping_list.txt --city "ראשון לציון" --max-stores 2

# 3. Find an exact product and pin it in the list with @barcode
.venv/bin/python -m grocery_checker search "ביצים L" --city "ראשון לציון"
```

List format (`shopping_list.txt`): one item per line, optional `*qty` at the end (kg for produce),
optional `@barcode` to lock an exact product, `#` for comments.

Matching: the same barcode across chains is an exact comparison. Produce (sold by kg) is compared
by the cheapest per-kg item per store. Items marked `~` are approximate name matches; pin them with `@barcode`.

Promotions: PromoFull files are downloaded with the prices. Deals for all customers ("2 ב-15", "ב-9.90",
"השני ב-…", per-kg deals) are applied when the quantity qualifies, with the expiry date shown; coupons,
gift/"1+1" deals and implausible prices are skipped. Club-only deals are off by default (toggle in the UI).
If the quantity is just short of a deal, the result shows a 💡 hint.

Limitations: Netto Hisachon (נטו חיסכון) does not
appear in the Ministry of Economy's list of chains that publish price files.

Sources: shufersal / carrefour / hazi-hinam / laibcatalog (Victory) are open portals;
אושר עד, יוחננוף, רמי לוי use url.publishedprices.co.il with the public usernames
(`osherad`, `yohananof`, `RamiLevi`, empty password) published on the Ministry's page.

Web UI: autocomplete with product photos, brand and size; live barcode scanning with the camera
(📷 — BarcodeDetector, or ZXing loaded from jsDelivr on browsers without it, e.g. iPhone Safari; needs https or
localhost, otherwise it falls back to taking a photo); mobile layout with bottom navigation.
Photos come from Rami Levy's product CDN (studio packshots), then Open Food Facts only when the photos are
moderator-validated. Tap a photo in the list/results to hide a wrong one. Cached in `data/images/`.

## Phone access away from home (Tailscale)

1. Install Tailscale on the Mac and on the phone, and sign in to the same account on both.
2. Start the app on the Mac: `.venv/bin/python -m grocery_checker serve --no-browser`
3. Once, on the Mac: `tailscale serve --bg 8765`. It prints a private https address such as
   `https://<mac-name>.<tailnet>.ts.net/`. Open that address on the phone and use "Add to Home Screen".

Only devices signed in to your tailnet can reach it (not the public internet), and https makes live
camera scanning work. The Mac must be on and awake (System Settings → Battery → prevent sleep on power adapter).

## Running on a cloud server (no computer needed)

Files in `deploy/`: an Ubuntu server (e.g. Oracle Cloud Always Free, Jerusalem region) runs the web UI as a
systemd service on 127.0.0.1, refreshes prices at 06:00 and 14:00 Israel time (`grocery-update.timer`), and is
reachable only through Tailscale (`tailscale serve`, private https; no ports are opened).

```bash
./deploy/push.sh <server-ip> ~/Downloads/<ssh-key>.key   # copy code + install; re-run to update the code
```
