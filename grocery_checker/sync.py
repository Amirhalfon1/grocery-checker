"""Chains whose price sites refuse servers abroad (GitHub, Render) are downloaded on the home computer
and sent to GitHub (branch "local-data"); the daily GitHub job merges them into the published prices.

  computer:  push_local()   – after each price update of the local server
  GitHub:    python -m grocery_checker merge-local extra.db.gz
"""
from __future__ import annotations

import gzip
import os
import shutil
import sqlite3
import subprocess
import tempfile
from pathlib import Path

# refused from abroad (checked from GitHub, Dec 2026): 403 / no answer
# (these come only from the computer; the others are sent as a backup for days their site fails there)
LOCAL_CHAINS = ("hazi_hinam", "carrefour", "victory", "super_pharm", "mahsani_hashuk")
_TABLES = ("stores", "prices", "price_history", "fetches", "promos", "promo_fetches")
ROOT = Path(__file__).resolve().parent.parent
BRANCH = "local-data"


def export(db_path: Path, out: Path, cities: list[str]) -> int:
    """These chains' branches in the area only, into a small separate database. Returns the number of prices."""
    from grocery_checker import service
    out.unlink(missing_ok=True)
    con = sqlite3.connect(out)
    con.execute("ATTACH DATABASE ? AS src", (str(db_path),))
    in_area, _ = service.city_filter(service.open_cities(), cities)
    keys = [(s["chain"], s["store_id"]) for s in service.open_db().stores()
            if in_area(s)]  # the other chains too: GitHub uses them when its own copy is older
    with con:
        con.execute("CREATE TEMP TABLE area (chain TEXT, store_id INTEGER)")
        con.executemany("INSERT INTO area VALUES (?, ?)", keys)
        for t in _TABLES:
            cond = "" if t == "stores" else " AND store_id IN (SELECT store_id FROM area a WHERE a.chain = t.chain)"
            con.execute(f"CREATE TABLE {t} AS SELECT * FROM src.{t} t WHERE chain IN (SELECT chain FROM area){cond}")
    n = con.execute("SELECT count(*) FROM prices").fetchone()[0]
    con.execute("DETACH DATABASE src")
    con.close()
    return n


def merge(db_path: Path, extra: Path, log=print) -> None:
    """Replace these chains in the main database with the computer's copy when it is newer."""
    from grocery_checker import products, promos
    from grocery_checker.db import DB
    db = DB(db_path)
    con = db.conn
    con.executescript(promos.SCHEMA)  # a first database may not have the deals tables yet
    con.execute("ATTACH DATABASE ? AS x", (str(extra),))
    for chain in [r[0] for r in con.execute("SELECT DISTINCT chain FROM x.fetches ORDER BY 1")]:
        new = con.execute("SELECT max(fetched_at) FROM x.fetches WHERE chain = ?", (chain,)).fetchone()[0]
        old = con.execute("SELECT max(fetched_at) FROM main.fetches WHERE chain = ?", (chain,)).fetchone()[0]
        if not new or (old and old >= new):
            log(f"{chain}: אין עדכון מהמחשב ({new or 'אין'})")
            continue
        if chain not in LOCAL_CHAINS:  # all of its branches must be newer, not just one
            have = {r[0]: r[1] for r in con.execute("SELECT store_id, fetched_at FROM main.fetches WHERE chain = ?", (chain,))}
            mine = {r[0]: r[1] for r in con.execute("SELECT store_id, fetched_at FROM x.fetches WHERE chain = ?", (chain,))}
            if any(mine.get(sid, "") <= at for sid, at in have.items()):
                new_ones = [sid for sid in mine if sid not in have]  # e.g. a city just added: only what's missing
                with con:
                    for sid in new_ones:
                        for t in _TABLES:
                            con.execute(f"INSERT OR IGNORE INTO main.{t} SELECT * FROM x.{t} WHERE chain = ? AND store_id = ?", (chain, sid))
                log(f"{chain}: נשאר העותק של GitHub" + (f", נוספו {len(new_ones)} סניפים חדשים" if new_ones else ""))
                continue
        with con:
            for t in _TABLES:
                if t != "price_history":
                    con.execute(f"DELETE FROM main.{t} WHERE chain = ?", (chain,))
                con.execute(f"INSERT OR IGNORE INTO main.{t} SELECT * FROM x.{t} WHERE chain = ?", (chain,))
        n = con.execute("SELECT count(*) FROM main.prices WHERE chain = ?", (chain,)).fetchone()[0]
        log(f"{chain}: {n} מחירים מהמחשב ({new})")
    con.execute("DETACH DATABASE x")
    products.rebuild(db)


def push_local(db_path: Path, cities: list[str], log=print) -> bool:
    """Send these chains to GitHub, if this folder is the app's git repository. Uses the computer's
    saved GitHub login (the same one used to upload the code); never asks for one."""
    try:
        remote = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                                capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        n = export(db_path, tmp / "extra.db", cities)
        if not n:
            return False
        repo = tmp / "repo"
        repo.mkdir()
        with open(tmp / "extra.db", "rb") as src, gzip.open(repo / "extra.db.gz", "wb", 6) as dst:
            shutil.copyfileobj(src, dst)
        # GitHub runs a job on push only if the branch itself has it: the same job file as on main
        wf = ROOT / ".github" / "workflows" / "prices.yml"
        if wf.exists():
            (repo / ".github" / "workflows").mkdir(parents=True)
            shutil.copy(wf, repo / ".github" / "workflows" / "prices.yml")
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True,
                                        env=env, timeout=300, check=True)
        try:
            git("init", "-q", "-b", BRANCH)
            git("add", "-A")
            git("-c", "user.name=grocery-checker", "-c", "user.email=grocery-checker@users.noreply.github.com",
                "commit", "-qm", "prices of chains that refuse servers abroad")
            git("push", "-q", "--force", remote, f"HEAD:{BRANCH}")  # one commit only: no history piles up
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            log(f"✗ שליחת {', '.join(LOCAL_CHAINS)} ל-GitHub נכשלה: {getattr(e, 'stderr', '') or e}")
            return False
    log(f"נשלחו ל-GitHub {n} מחירים של רשתות שחוסמות שרתים בחו״ל")
    return True
