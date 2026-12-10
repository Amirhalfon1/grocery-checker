#!/usr/bin/env bash
# One time: copy the lists from this computer to the private dataset <user>/grocery-data
# (files that are already there are not overwritten).   deploy/hf_seed.sh <user>
set -euo pipefail
USER_NAME="${1:?usage: deploy/hf_seed.sh <user>}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

git clone -q "https://huggingface.co/datasets/$USER_NAME/grocery-data" "$TMP/data"
cd "$TMP/data"
for f in "$ROOT/shopping_list.txt" "$ROOT/data/list_ima.txt" "$ROOT/data/auto_area.json"; do
  [ -f "$f" ] && [ ! -f "$(basename "$f")" ] && cp "$f" . && echo "מעתיק $(basename "$f")"
done
git add -A
if git diff --cached --quiet; then echo "הכול כבר שם."; exit 0; fi
git commit -qm "lists from the computer"
git push -q
echo "הרשימות הועתקו."
