"""LLM usage: one row per LLM call in TWO places.

  provider LLM_GATEWAY_CALLS        content-free: tenant, agent, model, status, tokens. NO user.   (platform dashboards)
  customer GROWACTIVE_LLMUSAGE      the same call WITH the user and run id, in the customer's own container
                                    (customer admin dashboard: usage per user)

Same record as the single-tenant user-story-agent hook (llm.on_call): pass it to record_llm_call().
"""
import datetime as dt
import os
import uuid

from . import quota, runs, writer
from .config import AGENT_ID, TENANT_MODE
from .context import caller_or_none

# The platform's weighting (as the llm-gateway's usage shipper and every agent writes it):
#   WEIGHTED = input + cache_write + output + CACHE_READ_WEIGHT x cache_read
CACHE_READ_WEIGHT = float(os.environ.get("CACHE_READ_WEIGHT", "0.1"))

_PROVIDER_SQL = ('INSERT INTO "LLM_GATEWAY_CALLS" ("CALL_KEY","CALLED_AT","TENANT_ID","SUBDOMAIN","CLIENT","AGENT",'
                 '"MODEL_FAMILY","STATUS","ORIGIN","ERROR_TYPE","INPUT_TOKENS","OUTPUT_TOKENS","CACHE_WRITE_TOKENS",'
                 '"CACHE_READ_TOKENS","WEIGHTED_TOKENS","DURATION_MS","RESOURCE_GROUP","DEPLOYMENT_ID") '
                 'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)')
_TENANT_SQL = ('INSERT INTO "GROWACTIVE_LLMUSAGE" ("CALL_KEY","CALLED_AT","USER_ID","AGENT","RUN_ID","MODEL_FAMILY",'
               '"STATUS","ORIGIN","ERROR_TYPE","INPUT_TOKENS","OUTPUT_TOKENS","CACHE_WRITE_TOKENS","CACHE_READ_TOKENS",'
               '"WEIGHTED_TOKENS","DURATION_MS") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)')


def _s(v, n):
    return str(v)[:n] if v not in (None, "") else None


def record_llm_call(rec: dict) -> None:
    """rec: called_at, status, error_type, duration_ms, origin, model_family, deployment_id, resource_group,
    run_id (optional: else the run started with run_start in this context),
    usage={input_tokens, output_tokens, cache_creation_input_tokens, cache_read_input_tokens}.
    Tenant and user come from the current context. CLIENT = the customer's subdomain, ORIGIN defaults to
    'aicore-direct', CALL_KEY = uuid hex, as on the platform. A failed call without usage has NULL tokens."""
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
    key = uuid.uuid4().hex
    at = rec.get("called_at") or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    fam, status = _s(rec.get("model_family"), 16), int(rec.get("status") or 0)
    origin = _s(rec.get("origin") or "aicore-direct", 16)
    err, dur = _s(rec.get("error_type"), 128), int(rec.get("duration_ms") or 0)
    run_id = _s(rec.get("run_id") or runs.current(), 64)
    agent = (AGENT_ID or "unknown")[:64]
    writer.provider(_PROVIDER_SQL, (key, at, c.tenant_id[:64], _s(c.subdomain, 128), _s(c.subdomain or c.tenant_id, 64),
                                    agent, fam, status, origin, err, inp, out, cw, cr, weighted, dur,
                                    _s(rec.get("resource_group"), 64), _s(rec.get("deployment_id"), 32)))
    writer.tenant(c.tenant_id, _TENANT_SQL, (key, at, _s(c.user, 256), agent, run_id, fam, status, origin, err,
                                             inp, out, cw, cr, weighted, dur))
    runs.add_call(run_id, inp or 0, out or 0, weighted or 0)
    quota.add(c.tenant_id, weighted or 0)
