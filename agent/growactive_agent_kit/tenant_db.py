"""The customer's own HDI container.

cds-mtxs creates one container per customer through Service Manager and labels its binding with the tenant id.
We look that binding up (cached), and keep a small connection pool per tenant. Never a shared connection across
customers: every function takes the tenant id explicitly.
"""
import json
import threading
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from .bindings import binding
from .config import SINGLE_HDI_FILE, SM_BINDING, TENANT_MODE

_CRED_TTL = 600          # seconds a tenant's credentials are cached
_POOL_SIZE = 4

_tok = {"v": None, "exp": 0.0}
_creds: dict[str, tuple[float, dict]] = {}
_pools: dict[str, list] = {}
_lock = threading.Lock()


class TenantNotFound(Exception):
    pass


def _sm_token(sm: dict) -> str:
    if _tok["v"] and time.time() < _tok["exp"] - 60:
        return _tok["v"]
    data = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": sm["clientid"],
                                   "client_secret": sm["clientsecret"]}).encode()
    with urllib.request.urlopen(urllib.request.Request(sm["url"].rstrip("/") + "/oauth/token", data=data), timeout=30) as r:
        t = json.load(r)
    _tok.update(v=t["access_token"], exp=time.time() + int(t.get("expires_in", 600)))
    return _tok["v"]


def credentials(tenant_id: str) -> dict:
    """host, port, user, password, schema, certificate ... of this tenant's container."""
    if TENANT_MODE == "single":
        return json.loads(Path(SINGLE_HDI_FILE).read_text(encoding="utf-8"))
    hit = _creds.get(tenant_id)
    if hit and time.time() - hit[0] < _CRED_TTL:
        return hit[1]
    sm = binding(SM_BINDING)
    q = urllib.parse.quote(f"tenant_id eq '{tenant_id}'")
    req = urllib.request.Request(f"{sm['sm_url'].rstrip('/')}/v1/service_bindings?labelQuery={q}",
                                 headers={"Authorization": "Bearer " + _sm_token(sm)})
    with urllib.request.urlopen(req, timeout=30) as r:
        items = [b for b in json.load(r).get("items", []) if b.get("ready", True) and b.get("credentials")]
    if not items:
        raise TenantNotFound(f"No database for tenant {tenant_id} (not subscribed, or subscription still running)")
    c = max(items, key=lambda b: b.get("created_at", ""))["credentials"]
    _creds[tenant_id] = (time.time(), c)
    return c


def schema(tenant_id: str) -> str:
    """The tenant container's schema, for SQL that names it (e.g. '"{S}"."TABLE"')."""
    return credentials(tenant_id)["schema"]


def _connect(c: dict):
    from hdbcli import dbapi
    con = dbapi.connect(address=c["host"], port=int(c["port"]), user=c["user"], password=c["password"],
                        encrypt=True, sslValidateCertificate=True, currentSchema=c["schema"])
    con.setautocommit(True)
    return con


@contextmanager
def connection(tenant_id: str):
    """with connection(tenant) as con: ...   (schema already set to the tenant's container)"""
    key = "single" if TENANT_MODE == "single" else tenant_id
    with _lock:
        pool = _pools.setdefault(key, [])
        con = pool.pop() if pool else None
    if con is None:
        con = _connect(credentials(tenant_id))
    ok = False
    try:
        yield con
        ok = True
    finally:
        if ok and con.isconnected():
            with _lock:
                if len(_pools[key]) < _POOL_SIZE:
                    _pools[key].append(con)
                    return
        try:
            con.close()
        except Exception:
            pass
        if not ok:
            _creds.pop(tenant_id, None)   # password rotated or container replaced: look it up again next time


def query(tenant_id: str, sql: str, params: tuple = ()) -> list[dict]:
    with connection(tenant_id) as con:
        cur = con.cursor()
        try:
            cur.execute(sql, params)
            if not cur.description:
                return []
            cols = [d[0].lower() for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            cur.close()


def execute(tenant_id: str, sql: str, params: tuple = ()) -> None:
    with connection(tenant_id) as con:
        cur = con.cursor()
        try:
            cur.execute(sql, params)
        finally:
            cur.close()
