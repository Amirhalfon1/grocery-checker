"""Keeps her own small files (shopping lists, chosen area) in a private Hugging Face dataset,
for when the app runs on Hugging Face Spaces, where the disk is wiped on every restart.

Active only when HF_TOKEN is set (a Space secret). Everything else (prices, pictures) is
downloaded again after a restart.
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

_API = "https://huggingface.co"
TOKEN = os.environ.get("HF_TOKEN", "")
# "<user>/grocery-data"; the user name comes from the Space (SPACE_AUTHOR_NAME is set by Hugging Face)
REPO = os.environ.get("GC_DATA_REPO") or (
    f"{os.environ['SPACE_AUTHOR_NAME']}/grocery-data" if os.environ.get("SPACE_AUTHOR_NAME") else "")


def enabled() -> bool:
    return bool(TOKEN and REPO)


def _req(method: str, url: str, data: bytes | None = None, ctype: str = "application/json") -> bytes:
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


_public = False


def _ensure_repo() -> None:
    global _public
    try:
        info = json.loads(_req("GET", f"{_API}/api/datasets/{REPO}"))
        _public = not info.get("private", False)
        if _public:  # the lists are private: never save them to a public repository
            print(f"המאגר {REPO} ציבורי – הרשימות לא יישמרו בו עד שיהפוך ל-Private", flush=True)
        return
    except urllib.error.HTTPError as e:
        if e.code not in (401, 404):
            raise
    try:
        _req("POST", f"{_API}/api/repos/create",
             json.dumps({"type": "dataset", "name": REPO.split("/")[1], "private": True}).encode())
        print(f"נוצר מאגר פרטי לרשימות: {REPO}", flush=True)
    except urllib.error.HTTPError as e:
        if e.code != 409:  # 409 = already exists
            raise


def pull(files: list[Path]) -> None:
    """At start-up: bring back her files from the dataset (missing ones are left alone)."""
    if not enabled():
        return
    try:
        _ensure_repo()
    except Exception as e:
        print(f"מאגר הרשימות לא זמין: {e}", flush=True)
        return
    for f in files:
        try:
            data = _req("GET", f"{_API}/datasets/{REPO}/resolve/main/{f.name}")
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                print(f"טעינת {f.name} נכשלה: {e}", flush=True)
        except Exception as e:
            print(f"טעינת {f.name} נכשלה: {e}", flush=True)


_pending: dict[str, Path] = {}
_lock = threading.Lock()
_timer: threading.Timer | None = None


def push(f: Path) -> None:
    """After a change: save the file to the dataset a few seconds later (several quick edits = one save)."""
    global _timer
    if not enabled():
        return
    if _public:
        try:  # maybe it was made private since
            _ensure_repo()
        except Exception:
            pass
        if _public:
            return
    with _lock:
        _pending[f.name] = f
        if _timer is None:
            _timer = threading.Timer(5, _flush)
            _timer.daemon = True
            _timer.start()


def _flush() -> None:
    global _timer
    with _lock:
        files, _timer = dict(_pending), None
        _pending.clear()
    lines = [{"key": "header", "value": {"summary": "update " + ", ".join(sorted(files)), "description": ""}}]
    for name, f in files.items():
        if f.exists():
            lines.append({"key": "file", "value": {"path": name, "encoding": "base64",
                                                   "content": base64.b64encode(f.read_bytes()).decode()}})
    body = "\n".join(json.dumps(x) for x in lines).encode()
    for attempt in range(3):
        try:
            _req("POST", f"{_API}/api/datasets/{REPO}/commit/main", body, "application/x-ndjson")
            return
        except Exception as e:
            print(f"שמירת {', '.join(files)} נכשלה (ניסיון {attempt + 1}): {e}", flush=True)
            time.sleep(10)


# ---------- prices on a small free server (Render): a ready database made each day by GitHub Actions ----------
PRICES_URL = os.environ.get("GC_PRICES_URL", "")  # folder of the release: .../releases/download/prices
_stamp = ""


def _get(url: str, timeout: int = 300):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "grocery-checker"}), timeout=timeout)


def fetch_prices(db_path: Path) -> bool:
    """Download the database if the one online is newer; swap it in at once (open requests keep the old file)."""
    import gzip
    import shutil
    global _stamp
    try:
        with _get(f"{PRICES_URL}/stamp.txt", 30) as r:
            stamp = r.read().decode().strip()
    except Exception as e:
        print(f"בדיקת מחירים חדשים נכשלה: {e}", flush=True)
        return False
    if stamp == _stamp and db_path.exists():
        return False
    tmp = db_path.with_suffix(".download")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    t = time.time()
    try:
        with _get(f"{PRICES_URL}/prices.db.gz") as r, gzip.open(r) as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(tmp, db_path)
    except Exception as e:
        print(f"הורדת המחירים נכשלה: {e}", flush=True)
        tmp.unlink(missing_ok=True)
        return False
    _stamp = stamp
    print(f"מחירים מ-{stamp} נטענו ({time.time() - t:.0f} שניות)", flush=True)
    return True


_checking = threading.Lock()
_asked = 0.0  # when GitHub was last asked to prepare new prices


def refresh(db_path: Path) -> None:
    """She opened the app: load newer prices if they are published; if the published ones are over
    7 hours old, ask GitHub to prepare new ones (about half an hour; at most about 3 times a day)."""
    if not _checking.acquire(blocking=False):
        return
    try:
        fetch_prices(db_path)
        _ask_for_prices()
    finally:
        _checking.release()


def _ask_for_prices() -> None:
    global _asked
    token = os.environ.get("GC_GITHUB_TOKEN", "")  # set by the owner on the server; without it only the fixed hours
    repo = re.match(r"https://github\.com/([^/]+/[^/]+)/", PRICES_URL)
    if not token or not repo or not _stamp or time.time() - _asked < 2 * 3600:
        return
    if time.time() - datetime.fromisoformat(_stamp).timestamp() < 7 * 3600:
        return
    _asked = time.time()
    try:
        urllib.request.urlopen(urllib.request.Request(
            f"https://api.github.com/repos/{repo.group(1)}/actions/workflows/prices.yml/dispatches",
            data=b'{"ref": "main"}', method="POST",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "User-Agent": "grocery-checker"}), timeout=30).close()
        print("התבקש עדכון מחירים מ-GitHub", flush=True)
    except Exception as e:
        print(f"בקשת עדכון מחירים נכשלה: {e}", flush=True)


def prices_loop(db_path: Path) -> None:
    while True:
        time.sleep(3 * 3600 if _stamp else 300)  # no prices yet: try again soon
        fetch_prices(db_path)
