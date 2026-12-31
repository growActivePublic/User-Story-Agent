"""Audit log: one row per Generate run - who, when, which model, how many tokens, outcome.

Stored in SQLite (audit.db) next to the other runtime data: on the mounted /data volume in Kyma (DATA_DIR), else in agent/.
The user comes from the XSUAA token the shared approuter forwards ("Authorization: Bearer <jwt>"). The token is only DECODED
here, not verified: the app is reachable only through the approuter (network policy), which has already validated it.
In TENANT_MODE=multi the agent-kit middleware has verified it before any /api/* handler runs, and every customer
has its own audit.db in its own folder (tenancy.tenant_dir()).
"""
import base64
import csv
import datetime as dt
import io
import json
import os
import sqlite3
import threading
from pathlib import Path

import tenancy

_lock = threading.Lock()
_ready: set = set()
COLUMNS = ["id", "started_at", "finished_at", "duration_s", "user_name", "user_email", "status", "model",
           "input_tokens", "output_tokens", "total_tokens", "llm_calls", "used_llm", "scope_items", "countries", "output_file", "error"]


def _conn() -> sqlite3.Connection:
    db = tenancy.tenant_dir() / "audit.db"
    if db not in _ready:   # each customer's database is created on first use
        _ready.add(db)
        _init(db)
    c = sqlite3.connect(db, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    """Single mode: open the database at start (multi: on each customer's first use)."""
    if not tenancy.kit.MULTI:
        _conn().close()


def _init(db: Path) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db, timeout=15) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, finished_at TEXT, duration_s REAL,
            user_name TEXT, user_email TEXT, status TEXT, model TEXT,
            input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, total_tokens INTEGER DEFAULT 0,
            llm_calls INTEGER DEFAULT 0, used_llm INTEGER DEFAULT 0, scope_items TEXT, countries TEXT, output_file TEXT, error TEXT)""")
        # A pod restart mid-run leaves "running" rows behind - close them honestly.
        c.execute("UPDATE runs SET status='interrupted', finished_at=? WHERE status='running'", (_now(),))


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def user_from_auth(header: str | None) -> dict:
    """{'name','email'} from the forwarded JWT; 'local user' when running without the approuter."""
    try:
        tok = (header or "").split(" ", 1)[1]
        p = tok.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        email = claims.get("email") or claims.get("user_name") or ""
        name = " ".join(x for x in (claims.get("given_name"), claims.get("family_name")) if x) or claims.get("user_name") or email
        return dict(name=name or "unknown", email=email)
    except Exception:
        return dict(name="local user", email="")


def start(user: dict, scope_ids: list, countries: list, used_llm: bool) -> int:
    with _lock, _conn() as c:
        cur = c.execute("INSERT INTO runs (started_at, user_name, user_email, status, used_llm, scope_items, countries) VALUES (?,?,?,?,?,?,?)",
                        (_now(), user["name"], user["email"], "running", int(bool(used_llm)), ", ".join(scope_ids), ", ".join(countries)))
        return cur.lastrowid


def finish(run_id: int, status: str, usage: dict, output_file: str = "", error: str = "", used_llm: bool | None = None) -> None:
    with _lock, _conn() as c:
        row = c.execute("SELECT started_at FROM runs WHERE id=?", (run_id,)).fetchone()
        now = _now()
        dur = (dt.datetime.fromisoformat(now) - dt.datetime.fromisoformat(row["started_at"])).total_seconds() if row else None
        i, o = int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))
        c.execute("""UPDATE runs SET finished_at=?, duration_s=?, status=?, model=?, input_tokens=?, output_tokens=?, total_tokens=?,
                     llm_calls=?, used_llm=COALESCE(?, used_llm), output_file=?, error=? WHERE id=?""",
                  (now, dur, status, usage.get("model") or "", i, o, i + o, int(usage.get("calls", 0)),
                   None if used_llm is None else int(bool(used_llm)), output_file, (error or "")[:500], run_id))


def rows(limit: int = 500) -> list:
    """Multi: a normal user sees only their own runs; the company's admin (SaaS_TenantAdmin) sees all of them."""
    kit = tenancy.kit
    with _lock, _conn() as c:
        if kit.MULTI and not kit.is_tenant_admin():
            return [dict(r) for r in c.execute("SELECT * FROM runs WHERE lower(trim(user_email)) = ? ORDER BY id DESC LIMIT ?",
                                               (kit.caller().user, limit))]
        return [dict(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))]


def csv_text() -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLUMNS)
    for r in reversed(rows(100000)):
        w.writerow([r[k] for k in COLUMNS])
    return buf.getvalue()
