"""Monthly token budget per customer (provider TENANT_QUOTAS, set by GrowActive in the platform dashboard).

    check()      before an LLM call: raises QuotaExceeded (HTTP 429) when the budget is used up AND the customer's
                 overage setting is 'block'. No budget set = unlimited.
Usage = WEIGHTED_TOKENS of this calendar month (UTC) in LLM_GATEWAY_CALLS. Cached for 60 s per customer; calls made
here are added to the cache at once. If the provider database cannot be read, calls are allowed (and logged).
"""
import datetime as dt
import threading
import time

from . import writer
from .config import TENANT_MODE
from .context import caller

_TTL = 60
_cache: dict[str, dict] = {}
_lock = threading.Lock()


class QuotaExceeded(Exception):
    status = 429

    def __init__(self, message="Your company's monthly AI budget is used up. Ask your administrator."):
        super().__init__(message)


def _month_start(now=None):
    n = now or dt.datetime.now(dt.timezone.utc)
    return dt.datetime(n.year, n.month, 1)


def status(tenant_id: str) -> dict:
    """{'limit': int | None, 'overage': 'allow' | 'block', 'used': int}"""
    month = _month_start()
    with _lock:
        hit = _cache.get(tenant_id)
        if hit and time.time() - hit["t"] < _TTL and hit["month"] == month:
            return dict(hit)
    q = writer.provider_query('SELECT "MONTHLY_TOKENS", "OVERAGE" FROM "TENANT_QUOTAS" WHERE "TENANT_ID" = ?', (tenant_id,))
    u = writer.provider_query('SELECT COALESCE(SUM("WEIGHTED_TOKENS"), 0) AS "USED" FROM "LLM_GATEWAY_CALLS" '
                              'WHERE "TENANT_ID" = ? AND "CALLED_AT" >= ?', (tenant_id, month))
    st = dict(t=time.time(), month=month,
              limit=int(q[0]["monthly_tokens"]) if q and q[0]["monthly_tokens"] is not None else None,
              overage=(q[0]["overage"] if q else None) or "allow", used=int(u[0]["used"] or 0) if u else 0)
    with _lock:
        _cache[tenant_id] = st
    return dict(st)


def add(tenant_id: str, weighted: int) -> None:
    with _lock:
        if tenant_id in _cache:
            _cache[tenant_id]["used"] += int(weighted or 0)


def check() -> None:
    if TENANT_MODE == "single":
        return
    tid = caller().tenant_id
    try:
        st = status(tid)
    except Exception as e:   # availability over cost: a DB hiccup must not stop every agent
        print(f"agent-kit quota: could not read the budget of {tid} ({type(e).__name__}); call allowed")
        return
    if st["limit"] is not None and st["used"] >= st["limit"] and st["overage"] == "block":
        raise QuotaExceeded()
