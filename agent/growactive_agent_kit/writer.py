"""Background writes to the PROVIDER container and to each CUSTOMER's container, and reads from the provider one.

Writes go through queues (one worker each, so rows of one container keep their order): a slow or unreachable
database never slows down or breaks an agent. Multi mode only; callers check TENANT_MODE first.
"""
import queue
import threading
import traceback

from . import tenant_db
from .bindings import binding
from .config import PROVIDER_HDI_BINDING

_pq: "queue.Queue[tuple]" = queue.Queue(maxsize=20000)
_tq: "queue.Queue[tuple]" = queue.Queue(maxsize=20000)
_w = {"con": None}
_r = {"con": None}
_start_lock = threading.Lock()
_read_lock = threading.Lock()
_started = [False]


def _connect():
    from hdbcli import dbapi
    c = binding(PROVIDER_HDI_BINDING)
    con = dbapi.connect(address=c["host"], port=int(c["port"]), user=c["user"], password=c["password"],
                        encrypt=True, sslValidateCertificate=True, currentSchema=c["schema"])
    con.setautocommit(True)
    return con


def _close(holder):
    try:
        if holder["con"]:
            holder["con"].close()
    except Exception:
        pass
    holder["con"] = None


def _provider_worker():
    while True:
        sql, params = _pq.get()
        for attempt in (1, 2):
            try:
                con = _w["con"] or _connect()
                _w["con"] = con
                cur = con.cursor()
                cur.execute(sql, params)
                cur.close()
                break
            except Exception:
                _close(_w)
                if attempt == 2:
                    print("agent-kit: provider write failed (row dropped)")
                    traceback.print_exc()


def _tenant_worker():
    while True:
        tenant, sql, params = _tq.get()
        try:
            tenant_db.execute(tenant, sql, params)   # pooled, looks the container up again after a failure
        except Exception:
            print(f"agent-kit: write for tenant {tenant} failed (row dropped)")
            traceback.print_exc()


def _start():
    with _start_lock:
        if not _started[0]:
            threading.Thread(target=_provider_worker, name="kit-provider-writer", daemon=True).start()
            threading.Thread(target=_tenant_worker, name="kit-tenant-writer", daemon=True).start()
            _started[0] = True


def provider(sql: str, params: tuple) -> None:
    """Queue one statement for the provider container (content-free tables only)."""
    _start()
    try:
        _pq.put_nowait((sql, params))
    except queue.Full:
        print("agent-kit: provider queue full, row dropped")


def tenant(tenant_id: str, sql: str, params: tuple) -> None:
    """Queue one statement for this customer's own container."""
    _start()
    try:
        _tq.put_nowait((tenant_id, sql, params))
    except queue.Full:
        print("agent-kit: tenant queue full, row dropped")


def provider_query(sql: str, params: tuple = ()) -> list[dict]:
    """Read from the provider container (quotas, usage totals). One connection, reconnects once."""
    with _read_lock:
        for attempt in (1, 2):
            try:
                con = _r["con"] or _connect()
                _r["con"] = con
                cur = con.cursor()
                try:
                    cur.execute(sql, params)
                    cols = [d[0].lower() for d in cur.description]
                    return [dict(zip(cols, row)) for row in cur.fetchall()]
                finally:
                    cur.close()
            except Exception:
                _close(_r)
                if attempt == 2:
                    raise
    return []
