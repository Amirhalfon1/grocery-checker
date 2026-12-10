#!/usr/bin/env bash
# Runs on the server (Ubuntu), from the unpacked bundle directory, as root.
set -euo pipefail
APP=/opt/grocery-checker
cd "$(dirname "$0")/.."

apt-get update -qq
apt-get install -y -qq python3 curl >/dev/null

id grocery >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin grocery
mkdir -p "$APP/data"
rm -rf "$APP/grocery_checker"
cp -r grocery_checker "$APP/"
[ -f "$APP/shopping_list.txt" ] || cp shopping_list.txt "$APP/" 2>/dev/null || touch "$APP/shopping_list.txt"
chown -R grocery:grocery "$APP"

cp deploy/grocery-checker.service deploy/grocery-update.service deploy/grocery-update.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now grocery-checker.service grocery-update.timer
systemctl restart grocery-checker.service

# First price download in the background (about 15 minutes) if there is no data yet.
[ -f "$APP/data/prices.db" ] || systemctl start --no-block grocery-update.service

# Tailscale: private network between this server and the phone (official installer).
if ! command -v tailscale >/dev/null; then
  curl -fsSL https://tailscale.com/install.sh | sh
fi
if ! tailscale status >/dev/null 2>&1; then
  echo ">>> פתחי את הקישור שיודפס עכשיו והתחברי לחשבון Tailscale שלך:"
  tailscale up --hostname grocery
fi
tailscale serve --bg 8765
echo
echo ">>> מוכן. הכתובת לטלפון:"
tailscale serve status
