"""Write run logs to the shared HDI container (growactive-tools-hdi).

  AGENT_AUDIT_LOG              - shared admin table (owned by another deployer): ONE row per run, written when it ends.
  LLM_GATEWAY_CALLS            - shared central table (owned by another deployer): ONE row per LLM call, ok or failed.
  AGENT_LOG_USER_STORY_AGENT   - this agent's own table: the steps of each run (db/src/*.hdbtable).

Enabled only when the HDI binding is mounted (HDI_CREDENTIALS_FILE, default /etc/hdi/credentials); locally it does
nothing. Writes go through a background queue so a slow or unreachable database never slows down or breaks a run.

TENANT_MODE=multi (SaaS): the run log goes to the CALLER'S OWN HDI container (one per customer, created by the
onboarding service, AGENT_LOG_USER_STORY_AGENT deployed there by it), LLM calls to the provider's central
LLM_GATEWAY_CALLS via growactive_agent_kit, and there is no AGENT_AUDIT_LOG (that table belongs to s4pc).
"""
import datetime as dt
import json
import os
import queue
import threading
import traceback
import uuid
from pathlib import Path

import growactive_agent_kit as kit

MULTI = kit.MULTI
AGENT_NAME = os.environ.get("AGENT_NAME", "user-story-agent")
LOG_TABLE = "AGENT_LOG_USER_STORY_AGENT"
_CRED = Path(os.environ.get("HDI_CREDENTIALS_FILE", "/etc/hdi/credentials"))
ENABLED = MULTI or _CRED.is_file()

_q: "queue.Queue[tuple[str | None, str, tuple]]" = queue.Queue(maxsize=10000)
_state = {"con": None, "schema": None}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)   # UTC, stored in a TIMESTAMP column


def _connect():
    from hdbcli import dbapi
    c = json.loads(_CRED.read_text(encoding="utf-8"))
    _state["schema"] = c["schema"]
    _state["con"] = dbapi.connect(address=c["host"], port=int(c["port"]), user=c["user"], password=c["password"],
                                  encrypt=True, sslValidateCertificate=True)
    return _state["con"]


def _local(sql: str) -> str:
    """Multi: the tenant connection already uses the tenant's schema."""
    return sql.replace('"{S}".', "")


def _write(tenant: str | None, sql: str, params: tuple) -> None:
    if MULTI:
        try:
            kit.tenant_db.execute(tenant, _local(sql), params)   # pooled, reconnects itself
        except Exception:
            print(f"hdi_log: write for tenant {tenant} failed (row dropped)")
            traceback.print_exc()
        return
    for attempt in (1, 2):   # one reconnect + retry
        try:
            con = _state["con"] or _connect()
            cur = con.cursor()
            cur.execute(sql.replace("{S}", _state["schema"]), params)
            cur.close()
            return
        except Exception:
            try:
                if _state["con"]:
                    _state["con"].close()
            except Exception:
                pass
            _state["con"] = None
            if attempt == 2:
                print("hdi_log: write failed (row dropped)")
                traceback.print_exc()


def _worker() -> None:
    while True:
        tenant, sql, params = _q.get()
        _write(tenant, sql, params)


def _put(sql: str, params: tuple) -> None:
    if not ENABLED:
        return
    tenant = None
    if MULTI:   # the tenant is taken now, in the caller's context: the writer thread has none
        c = kit.caller_or_none()
        if c is None:
            print("hdi_log: no tenant in context (row dropped)")
            return
        tenant = c.tenant_id
    try:
        _q.put_nowait((tenant, sql, params))
    except queue.Full:
        print("hdi_log: queue full, row dropped")


if ENABLED:
    threading.Thread(target=_worker, name="hdi-log", daemon=True).start()


def user_id(user: dict) -> str:
    """Multi: the verified caller (lower-case e-mail, as the launchpad and agent-kit use it)."""
    c = kit.caller_or_none() if MULTI else None
    if c is not None:
        return c.user[:256]
    return (user.get("email") or user.get("name") or "unknown")[:256]


def _own_filter() -> tuple[str, tuple]:
    """Multi: a normal user sees only their own runs; the company's admin (SaaS_TenantAdmin) sees all of them."""
    if MULTI and not kit.is_tenant_admin():
        return ' WHERE LOWER("USER") = ?', (kit.caller().user[:256],)
    return "", ()


def log(run_id: str, user: dict, step: str, message: str, level: str = "INFO", details: dict | None = None) -> None:
    """One line in AGENT_LOG_USER_STORY_AGENT."""
    _put(f'INSERT INTO "{{S}}"."{LOG_TABLE}" ("RUN_ID","TIMESTAMP","USER","LEVEL","STEP","MESSAGE","DETAILS") VALUES (?,?,?,?,?,?,?)',
         (run_id, _now(), user_id(user), level[:16], step[:64], (message or "")[:5000],
          json.dumps(details, default=str) if details else None))


def _query(sql: str, params: tuple = ()) -> list[dict]:
    """Read for the UI, on its own short-lived connection (the writer thread keeps its own). Multi: the caller's container."""
    if MULTI:
        return kit.tenant_db.query(kit.caller().tenant_id, _local(sql), params)
    from hdbcli import dbapi
    c = json.loads(_CRED.read_text(encoding="utf-8"))
    con = dbapi.connect(address=c["host"], port=int(c["port"]), user=c["user"], password=c["password"],
                        encrypt=True, sslValidateCertificate=True)
    try:
        cur = con.cursor()
        cur.execute(sql.replace("{S}", c["schema"]), params)
        cols = [d[0].lower() for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        con.close()


def _iso(v):
    return v.replace(tzinfo=dt.timezone.utc).isoformat(timespec="seconds") if isinstance(v, dt.datetime) else v


def runs(limit: int = 100) -> list[dict]:
    """Recent runs from the agent log table, newest first (multi: own runs, or all for the company admin)."""
    own, own_p = _own_filter()
    rows = _query(f'''SELECT "RUN_ID" AS run_id, MIN("TIMESTAMP") AS started, MAX("TIMESTAMP") AS last_ts, MAX("USER") AS user_id,
                             COUNT(*) AS lines,
                             MAX(CASE WHEN "LEVEL" = 'ERROR' THEN 1 ELSE 0 END) AS has_error,
                             MAX(CASE WHEN "STEP" = 'finish' THEN 1 ELSE 0 END) AS finished,
                             MAX(CASE WHEN "STEP" = 'start' THEN "MESSAGE" END) AS start_msg,
                             MAX(CASE WHEN "STEP" = 'finish' THEN "MESSAGE" END) AS finish_msg
                      FROM "{{S}}"."{LOG_TABLE}"{own} GROUP BY "RUN_ID" ORDER BY MIN("TIMESTAMP") DESC LIMIT ?''', own_p + (int(limit),))
    for r in rows:
        r["started"], r["last_ts"] = _iso(r["started"]), _iso(r["last_ts"])
        r["status"] = "error" if r["has_error"] else "done" if r["finished"] else "running / interrupted"
    return rows


def lines(run_id: str) -> list[dict]:
    """All log lines of one run, in order (multi: only if it is the caller's run, or the caller is the company admin)."""
    own, own_p = _own_filter()
    rows = _query(f'''SELECT "ID" AS id, "TIMESTAMP" AS ts, "USER" AS user_id, "LEVEL" AS level, "STEP" AS step,
                             "MESSAGE" AS message, TO_NVARCHAR("DETAILS") AS details
                      FROM "{{S}}"."{LOG_TABLE}"{own + " AND" if own else " WHERE"} "RUN_ID" = ? ORDER BY "ID"''',
                  own_p + (run_id,))
    for r in rows:
        r["ts"] = _iso(r["ts"])
    return rows


def audit(run_id: str, user: dict, started: dt.datetime, status: str, usage: dict, summary: str) -> None:
    """The run's single row in the shared AGENT_AUDIT_LOG (columns as defined by the table owner). Single mode only."""
    if MULTI:
        return
    tokens = int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
    msg = f"[{run_id}] {status.upper()}: {summary}"[:200]
    _put('INSERT INTO "{S}"."AGENT_AUDIT_LOG" ("USER","AGENT_NAME","LLM_MODEL","TOKEN_CONSUMPTION","TIMESTAMP","MESSAGE") VALUES (?,?,?,?,?,?)',
         (user_id(user), AGENT_NAME[:128], (usage.get("model") or "")[:64], tokens, started, msg))


# The platform's weighting (as the llm-gateway and the other agents write it):
#   WEIGHTED = input + cache_write + output + CACHE_READ_WEIGHT x cache_read
_W_CR = float(os.environ.get("CACHE_READ_WEIGHT", "0.1"))


def _s(v, n):
    return str(v)[:n] if v not in (None, "") else None


def gateway_call(rec: dict) -> None:
    """One row in the shared LLM_GATEWAY_CALLS table per LLM call (set as llm.on_call by the server).

    CLIENT = the signed-in user; ORIGIN = aicore-direct | anthropic-api | claude-login; STATUS = HTTP status
    (200 ok, AI Core's code on errors, 504 timeout, 500 other, 0 no response). CALL_KEY = uuid hex; a call without
    usage (failed) has NULL tokens. Multi: the provider's central table, with the tenant (growactive_agent_kit)."""
    if MULTI:
        kit.record_llm_call(rec)
        return
    u = rec.get("usage")
    n = (lambda k: int(u.get(k) or 0)) if u else (lambda k: None)
    inp, out, cw, cr = n("input_tokens"), n("output_tokens"), n("cache_creation_input_tokens"), n("cache_read_input_tokens")
    weighted = inp + cw + out + round(_W_CR * cr) if u else None
    _put('INSERT INTO "{S}"."LLM_GATEWAY_CALLS" ("CALL_KEY","CALLED_AT","CLIENT","AGENT","MODEL_FAMILY","STATUS","ORIGIN",'
         '"ERROR_TYPE","INPUT_TOKENS","OUTPUT_TOKENS","CACHE_WRITE_TOKENS","CACHE_READ_TOKENS","WEIGHTED_TOKENS",'
         '"DURATION_MS","RESOURCE_GROUP","DEPLOYMENT_ID") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
         (uuid.uuid4().hex, rec.get("called_at") or _now(), _s(user_id(rec.get("user") or {}), 64), AGENT_NAME[:64],
          _s(rec.get("model_family"), 16), int(rec.get("status") or 0), _s(rec.get("origin"), 16),
          _s(rec.get("error_type"), 128), inp, out, cw, cr, weighted, int(rec.get("duration_ms") or 0),
          _s(rec.get("resource_group"), 64), _s(rec.get("deployment_id"), 32)))
