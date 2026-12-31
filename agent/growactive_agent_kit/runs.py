"""Runs: one row per agent run in TWO places, and in-app notifications.

  customer GROWACTIVE_RUNS     the run WITH user and error message (customer's own container)
  provider AGENT_RUNS          the same run, CONTENT-FREE: tenant, agent, times, status, tokens, error TYPE. No user,
                               no message: the platform sees that an agent ran and what it used, never what was in it.

    run_start(run_id)                     when the user starts something (generation, analysis ...)
    run_end(run_id, "success" | "error", error_type="Timeout", error_message="...")
LLM calls made while the run is open (same context, or record_llm_call(run_id=...)) are summed into it.
"""
import contextvars
import datetime as dt
import threading
import time
import uuid

from . import writer
from .config import AGENT_ID, TENANT_MODE
from .context import caller, caller_or_none

_active: dict[tuple[str, str], dict] = {}     # (tenant, run_id) -> totals of an open run
_lock = threading.Lock()
_current = contextvars.ContextVar("growactive_run", default=None)


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _s(v, n):
    return str(v)[:n] if v not in (None, "") else None


def current() -> str | None:
    """The run started in this context (worker threads see it when started with carry/run_in_thread)."""
    return _current.get()


def run_start(run_id: str) -> None:
    if TENANT_MODE == "single":
        return
    c = caller()
    rid, now = _s(run_id, 64), _now()
    with _lock:
        _active[(c.tenant_id, rid)] = dict(t0=time.monotonic(), calls=0, inp=0, out=0, weighted=0)
    _current.set(rid)
    agent = (AGENT_ID or "unknown")[:64]
    writer.tenant(c.tenant_id,
                  'INSERT INTO "GROWACTIVE_RUNS" ("RUN_ID","AGENT","USER_ID","STARTED_AT","STATUS","LLM_CALLS",'
                  '"INPUT_TOKENS","OUTPUT_TOKENS","WEIGHTED_TOKENS") VALUES (?,?,?,?,?,0,0,0,0)',
                  (rid, agent, _s(c.user, 256), now, "running"))
    writer.provider('INSERT INTO "AGENT_RUNS" ("RUN_ID","TENANT_ID","SUBDOMAIN","AGENT","STARTED_AT","STATUS","LLM_CALLS",'
                    '"INPUT_TOKENS","OUTPUT_TOKENS","WEIGHTED_TOKENS") VALUES (?,?,?,?,?,?,0,0,0,0)',
                    (rid, c.tenant_id[:64], _s(c.subdomain, 128), agent, now, "running"))


def add_call(run_id: str | None, inp: int, out: int, weighted: int) -> None:
    c = caller_or_none()
    if not run_id or c is None:
        return
    with _lock:
        r = _active.get((c.tenant_id, run_id))
        if r:
            r["calls"] += 1
            r["inp"] += inp
            r["out"] += out
            r["weighted"] += weighted


def run_end(run_id: str, status: str = "success", error_type: str | None = None, error_message: str | None = None) -> None:
    """status: success | error. error_message stays in the customer's container; the provider gets error_type only."""
    if TENANT_MODE == "single":
        return
    c = caller()
    rid, now = _s(run_id, 64), _now()
    status = "error" if status == "error" else "success"
    with _lock:
        r = _active.pop((c.tenant_id, rid), None)
    etype = _s(error_type, 128) if status == "error" else None
    if r:
        vals = (now, status, int((time.monotonic() - r["t0"]) * 1000), r["calls"], r["inp"], r["out"], r["weighted"], etype)
        sets = '"ENDED_AT"=?,"STATUS"=?,"DURATION_MS"=?,"LLM_CALLS"=?,"INPUT_TOKENS"=?,"OUTPUT_TOKENS"=?,"WEIGHTED_TOKENS"=?,"ERROR_TYPE"=?'
    else:   # started before a pod restart: totals unknown, close it honestly
        vals = (now, status, etype)
        sets = '"ENDED_AT"=?,"STATUS"=?,"ERROR_TYPE"=?'
    writer.tenant(c.tenant_id, f'UPDATE "GROWACTIVE_RUNS" SET {sets},"ERROR_MESSAGE"=? WHERE "RUN_ID"=? AND "USER_ID"=?',
                  vals + (_s(error_message, 1000) if status == "error" else None, rid, _s(c.user, 256)))
    writer.provider(f'UPDATE "AGENT_RUNS" SET {sets} WHERE "TENANT_ID"=? AND "RUN_ID"=?', vals + (c.tenant_id[:64], rid))
    if _current.get() == rid:
        _current.set(None)
    if status == "error":
        notify(c.user, "run_failed", "Run failed", etype or "The run did not finish.", f"/{AGENT_ID}/")


def notify(user_id: str | None, kind: str, title: str, text: str = "", link: str | None = None) -> None:
    """In-app notification in the caller's customer container. user_id None = everyone, '#admins' = their admins."""
    if TENANT_MODE == "single":
        return
    c = caller()
    writer.tenant(c.tenant_id,
                  'INSERT INTO "GROWACTIVE_NOTIFICATIONS" ("ID","CREATED_AT","USER_ID","KIND","TITLE","TEXT","LINK") '
                  'VALUES (?,?,?,?,?,?,?)',
                  (uuid.uuid4().hex, _now(), _s(user_id, 256), _s(kind, 32), _s(title, 200), _s(text, 1000), _s(link, 300)))
