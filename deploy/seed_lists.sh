#!/usr/bin/env bash
# One time: copy the lists from this computer to the private dataset <user>/grocery-data
# (files that are already there are not overwritten).   deploy/hf_seed.sh <user>
set -euo pipefail
USER_NAME="${1:?usage: deploy/hf_seed.sh <user>}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# never put the lists in a public repository
if curl -sf "https://huggingface.co/api/datasets/$USER_NAME/grocery-data" | grep -q '"private":false'; then
  echo "המאגר grocery-data ציבורי! צריך להפוך אותו ל-Private (Settings של המאגר) לפני העתקת הרשימות."; exit 1
fi
git clone -q "https://huggingface.co/datasets/$USER_NAME/grocery-data" "$TMP/data"
cd "$TMP/data"
for f in "$ROOT/shopping_list.txt" "$ROOT/data/list_ima.txt" "$ROOT/data/auto_area.json"; do
  # lists: only if not there yet; the area: always (a new server starts with a default one)
  if [ -f "$f" ] && { [ ! -f "$(basename "$f")" ] || [ "$(basename "$f")" = auto_area.json ]; }; then
    cp "$f" . && echo "מעתיק $(basename "$f")"
  fi
done
git add -A
if git diff --cached --quiet; then echo "הכול כבר שם."; exit 0; fi
git -c user.name=grocery -c user.email=grocery@users.noreply.huggingface.co commit -qm "lists from the computer"
git push -q
echo "הרשימות הועתקו."
