"""Central LLM usage across ALL customers: one row per LLM call in the PROVIDER container (LLM_GATEWAY_CALLS,
provider-db/). It carries the tenant, so cost can be reported per customer and per agent.

Same record as the single-tenant user-story-agent hook (llm.on_call): pass it to record_llm_call().
Writes go through a background queue: a slow database never slows down an agent.
"""
import datetime as dt
import os
import queue
import threading
import traceback
import uuid

from .bindings import binding
from .config import AGENT_ID, PROVIDER_HDI_BINDING, TENANT_MODE
from .context import caller_or_none

# The platform's weighting (as the llm-gateway's usage shipper and every agent writes it):
#   WEIGHTED = input + cache_write + output + CACHE_READ_WEIGHT x cache_read
CACHE_READ_WEIGHT = float(os.environ.get("CACHE_READ_WEIGHT", "0.1"))

_q: "queue.Queue[tuple]" = queue.Queue(maxsize=10000)
_state = {"con": None, "started": False}
_lock = threading.Lock()

_SQL = ('INSERT INTO "LLM_GATEWAY_CALLS" ("CALL_KEY","CALLED_AT","TENANT_ID","SUBDOMAIN","CLIENT","AGENT","MODEL_FAMILY",'
        '"STATUS","ORIGIN","ERROR_TYPE","INPUT_TOKENS","OUTPUT_TOKENS","CACHE_WRITE_TOKENS","CACHE_READ_TOKENS",'
        '"WEIGHTED_TOKENS","DURATION_MS","RESOURCE_GROUP","DEPLOYMENT_ID") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)')


def _s(v, n):
    return str(v)[:n] if v not in (None, "") else None


def _connect():
    from hdbcli import dbapi
    c = binding(PROVIDER_HDI_BINDING)
    con = dbapi.connect(address=c["host"], port=int(c["port"]), user=c["user"], password=c["password"],
                        encrypt=True, sslValidateCertificate=True, currentSchema=c["schema"])
    con.setautocommit(True)
    return con


def _worker():
    while True:
        params = _q.get()
        for attempt in (1, 2):
            try:
                con = _state["con"] or _connect()
                _state["con"] = con
                cur = con.cursor()
                cur.execute(_SQL, params)
                cur.close()
                break
            except Exception:
                try:
                    if _state["con"]:
                        _state["con"].close()
                except Exception:
                    pass
                _state["con"] = None
                if attempt == 2:
                    print("agent-kit usage: write failed (row dropped)")
                    traceback.print_exc()


def _start():
    with _lock:
        if not _state["started"]:
            threading.Thread(target=_worker, name="llm-usage", daemon=True).start()
            _state["started"] = True


def record_llm_call(rec: dict) -> None:
    """rec: called_at, status, error_type, duration_ms, origin, model_family, deployment_id, resource_group,
    usage={input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens}.
    Tenant comes from the current context. CLIENT = the customer's subdomain (the gateway's "client"),
    ORIGIN defaults to 'aicore-direct' (an agent calling AI Core itself), CALL_KEY = uuid hex, as on the platform.
    No usage (a failed call) is stored as NULL tokens, not 0."""
    if TENANT_MODE == "single":
        return   # single mode keeps writing its own tables as before
    c = caller_or_none()
    if c is None:
        print("agent-kit usage: LLM call outside a tenant context (not recorded)")
        return
    u = rec.get("usage")
    n = (lambda k: int(u.get(k) or 0)) if u else (lambda k: None)
    inp, out, cw, cr = n("input_tokens"), n("output_tokens"), n("cache_creation_input_tokens"), n("cache_read_input_tokens")
    weighted = inp + cw + out + round(cr * CACHE_READ_WEIGHT) if u else None
    params = (uuid.uuid4().hex, rec.get("called_at") or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None),
              c.tenant_id[:64], _s(c.subdomain, 128), _s(c.subdomain or c.tenant_id, 64), (AGENT_ID or "unknown")[:64],
              _s(rec.get("model_family"), 16), int(rec.get("status") or 0), _s(rec.get("origin") or "aicore-direct", 16),
              _s(rec.get("error_type"), 128), inp, out, cw, cr, weighted,
              int(rec.get("duration_ms") or 0), _s(rec.get("resource_group"), 64), _s(rec.get("deployment_id"), 32))
    _start()
    try:
        _q.put_nowait(params)
    except queue.Full:
        print("agent-kit usage: queue full, row dropped")
