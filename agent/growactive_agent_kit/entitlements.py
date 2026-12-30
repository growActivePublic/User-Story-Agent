"""Is this customer allowed to use this agent? Reads GROWACTIVE_ENTITLEMENTS in the customer's own container
(written by the onboarding app). Cached for a minute, so switching an agent off takes effect within ~60 s."""
import datetime as dt
import threading
import time

from . import tenant_db
from .config import TENANT_MODE

_TTL = 60
_cache: dict[tuple[str, str], tuple[float, bool]] = {}
_lock = threading.Lock()


def is_entitled(tenant_id: str, agent_id: str) -> bool:
    if TENANT_MODE == "single":
        return True
    key = (tenant_id, agent_id)
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    rows = tenant_db.query(tenant_id, 'SELECT "ENABLED", "VALID_FROM", "VALID_TO" FROM "GROWACTIVE_ENTITLEMENTS" WHERE "AGENT_ID" = ?',
                           (agent_id,))
    today = dt.date.today()
    r = rows[0] if rows else None
    ok = bool(r and r["enabled"]
              and (r["valid_from"] is None or r["valid_from"] <= today)
              and (r["valid_to"] is None or today <= r["valid_to"]))
    with _lock:
        _cache[key] = (time.time(), ok)
    return ok
