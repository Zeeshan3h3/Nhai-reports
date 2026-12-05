"""SQLite store for officer verdicts and the audit trail (out/dpr.db).

Tables
  verdicts   the current verdict for each finding, keyed by check|title (stable across runs)
  audit_log  every action: who, when, what changed. Rows can be added but never changed or deleted.

    python src/db.py --import out/findings/verdicts.csv     one-time move of the old CSV verdicts
"""
from __future__ import annotations

import csv
import json
import sqlite3
import sys
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "out" / "dpr.db"
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS verdicts (
    key        TEXT PRIMARY KEY,
    finding_id TEXT,
    check_name TEXT,
    title      TEXT,
    verdict    TEXT NOT NULL CHECK (verdict IN ('true', 'false', 'unsure')),
    remarks    TEXT DEFAULT '',
    reviewer   TEXT DEFAULT '',
    updated    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    reviewer   TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT DEFAULT '',
    old_value  TEXT DEFAULT '',
    new_value  TEXT DEFAULT '',
    details    TEXT DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def session():
    """Open the database; commit if everything worked, undo if anything failed; always close."""
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    try:
        with con:
            yield con
    finally:
        con.close()


def _add_log(con, reviewer, action, target="", old="", new="", details=None) -> None:
    con.execute("INSERT INTO audit_log (at, reviewer, action, target, old_value, new_value, details) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (now(), reviewer or "unknown", action, target, old, new, json.dumps(details or {}, ensure_ascii=False)))


def log(reviewer, action, target="", old="", new="", details=None) -> None:
    """Record one action in the audit trail."""
    with _lock, session() as con:
        _add_log(con, reviewer, action, target, old, new, details)


def get_verdicts() -> dict[str, dict]:
    with session() as con:
        return {r["key"]: dict(r) for r in con.execute("SELECT * FROM verdicts")}


def set_verdict(key, finding_id, verdict, remarks, reviewer) -> None:
    """Save one verdict (or clear it when verdict is "") and log the change, both in one transaction."""
    check_name, title = key.split("|", 1)
    with _lock, session() as con:
        old = con.execute("SELECT verdict, remarks FROM verdicts WHERE key = ?", (key,)).fetchone()
        before = (f"{old['verdict']} | {old['remarks']}" if old['remarks'] else old['verdict']) if old else ""
        if verdict:
            con.execute("""INSERT INTO verdicts (key, finding_id, check_name, title, verdict, remarks, reviewer, updated)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(key) DO UPDATE SET finding_id = excluded.finding_id,
                             verdict = excluded.verdict, remarks = excluded.remarks,
                             reviewer = excluded.reviewer, updated = excluded.updated""",
                        (key, finding_id, check_name, title, verdict, remarks, reviewer, now()))
            after = f"{verdict} | {remarks}" if remarks else verdict
        else:
            con.execute("DELETE FROM verdicts WHERE key = ?", (key,))
            after = ""
        if before != after:
            _add_log(con, reviewer, "verdict" if verdict else "verdict_cleared", finding_id, before, after,
                     {"key": key})


def history(limit: int = 300) -> list[dict]:
    with session() as con:
        return [dict(r) for r in con.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))]


def memory() -> list[dict]:
    """Review memory, first step: per check, how many findings officers confirmed or rejected."""
    with session() as con:
        return [dict(r) for r in con.execute("""
            SELECT check_name, COUNT(*) AS reviewed,
                   SUM(verdict = 'true') AS confirmed, SUM(verdict = 'false') AS rejected,
                   ROUND(100.0 * SUM(verdict = 'false') / COUNT(*)) AS rejected_pct
            FROM verdicts GROUP BY check_name ORDER BY rejected DESC, reviewed DESC""")]


def import_csv(path: Path) -> int:
    """Move verdicts saved by the old CSV version into the database (safe to run twice)."""
    labels = {"✅ True": "true", "❌ False": "false", "❓ Unsure": "unsure"}
    n = 0
    with open(path, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r.get("check") and r["verdict"] in labels:
                set_verdict(f"{r['check']}|{r['title']}", r["finding_id"], labels[r["verdict"]], r["remarks"],
                            "import from verdicts.csv")
                n += 1
    return n


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--import":
        print(f"imported {import_csv(Path(sys.argv[2]))} verdicts into {DB}")
    else:
        print(__doc__)