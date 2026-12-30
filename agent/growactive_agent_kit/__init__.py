"""GrowActive agent-kit: run one agent deployment for many customers (SaaS).

    caller()                     who is calling: tenant_id, subdomain, user (inside a request)
    run_in_thread(fn, ...)       background work that keeps the caller
    tenant_db.query/execute      SQL in the caller's own HDI container
    record_llm_call(rec)         one row in the provider's central LLM usage table
    fastapi.install(app)         token + entitlement + role check for /api/*

TENANT_MODE=single keeps today's single-tenant behaviour (s4pc), so one codebase serves both.
"""
from . import tenant_db
from .config import TENANT_MODE
from .context import carry, caller, caller_or_none, run_in_thread
from .usage import record_llm_call

MULTI = TENANT_MODE == "multi"

__all__ = ["MULTI", "TENANT_MODE", "caller", "caller_or_none", "carry", "run_in_thread", "tenant_db", "record_llm_call"]
