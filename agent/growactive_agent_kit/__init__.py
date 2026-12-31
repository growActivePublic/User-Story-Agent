"""GrowActive agent-kit: run one agent deployment for many customers (SaaS).

    caller()                     who is calling: tenant_id, subdomain, user (inside a request)
    is_tenant_admin()            the caller is their company's admin (sees all of the company's runs)
    run_in_thread(fn, ...)       background work that keeps the caller; carry(fn) for thread pools
    tenant_db.query/execute      SQL in the caller's own HDI container
    run_start / run_end          one run: customer container (with user) + provider (content-free)
    record_llm_call(rec)         one LLM call: provider (content-free) + customer container (with user)
    quota_check()                before an LLM call: raises QuotaExceeded (429) when the budget is used up
    notify(user, kind, title)    in-app notification for the caller's company
    fastapi.install(app)         token + entitlement + role check for /api/*

TENANT_MODE=single keeps today's single-tenant behaviour (s4pc), so one codebase serves both.
"""
from . import tenant_db
from .config import TENANT_ADMIN_ROLE, TENANT_MODE
from .context import carry, caller, caller_or_none, run_in_thread
from .quota import QuotaExceeded
from .quota import check as quota_check
from .runs import current as current_run
from .runs import notify, run_end, run_start
from .usage import record_llm_call

MULTI = TENANT_MODE == "multi"


def is_tenant_admin() -> bool:
    """The caller is their company's admin (SaaS_TenantAdmin). Always False in single mode."""
    c = caller_or_none()
    return bool(MULTI and c is not None and c.scopes and c.has_role(TENANT_ADMIN_ROLE))


__all__ = ["MULTI", "TENANT_MODE", "caller", "caller_or_none", "carry", "run_in_thread", "tenant_db",
           "record_llm_call", "run_start", "run_end", "current_run", "notify", "quota_check", "QuotaExceeded",
           "is_tenant_admin"]
