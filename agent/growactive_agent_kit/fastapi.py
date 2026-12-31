"""FastAPI integration: one line per agent.

    from growactive_agent_kit.fastapi import install
    install(app)          # every /api/* request: token -> tenant -> entitled? -> user has the agent's role?

Inside a handler (or anything it calls): growactive_agent_kit.caller() gives tenant_id, subdomain, user.
"""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import entitlements, tenant_db
from .auth import AuthError, Caller, verify
import re

from .config import AGENT_ID, AGENT_ROLE, ROLE_PATTERN, TENANT_MODE
from .context import _current, set_caller

SINGLE = Caller(tenant_id="single", subdomain=None, user="unknown")


def check(authorization: str | None) -> Caller:
    """Raises AuthError(401/403) unless the caller may use this agent."""
    if TENANT_MODE == "single":
        return SINGLE
    if not AGENT_ID:
        raise RuntimeError("AGENT_ID is not set")
    if not re.fullmatch(ROLE_PATTERN, AGENT_ROLE):
        raise RuntimeError("AGENT_ROLE is not set (e.g. Y_User_Story_Agent, see srv/agents.json)")
    c = verify(authorization)
    if not c.has_role(AGENT_ROLE):
        raise AuthError(403, "You do not have the role for this agent. Ask your administrator.")
    try:
        if not entitlements.is_entitled(c.tenant_id, AGENT_ID):
            raise AuthError(403, "Your company has not activated this agent.")
    except tenant_db.TenantNotFound as e:
        raise AuthError(403, str(e))
    return c


def install(app: FastAPI, protect=lambda path: path.startswith("/api/")) -> None:
    """Checks every request whose path matches `protect` (default /api/*). Static UI files stay public:
    they hold no customer data, and the approuter has already logged the user in."""

    @app.middleware("http")
    async def _tenant(request: Request, call_next):
        if not protect(request.url.path):
            return await call_next(request)
        try:
            # blocking work (key download, Service Manager, DB) off the event loop
            c = await run_in_threadpool(check, request.headers.get("authorization"))
        except AuthError as e:
            return JSONResponse({"detail": str(e)}, status_code=e.status)
        token = set_caller(c)
        try:
            return await call_next(request)
        finally:
            _current.reset(token)
