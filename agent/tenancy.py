"""Where each caller's data lives.

TENANT_MODE=single (s4pc, local): one workspace, the same folders as before.
TENANT_MODE=multi (SaaS): every customer (tenant) gets its own folder on the volume, and inside it every user
gets their own workspace (uploads, settings, outputs, running job). Nothing is shared between customers:
  DATA_DIR/tenants/<tenant id>/profiles/                 template mappings of this customer
  DATA_DIR/tenants/<tenant id>/audit.db                  this customer's run audit
  DATA_DIR/tenants/<tenant id>/users/<user hash>/workspace, Output
The reference data (Process Navigator extract, SSCUI list) is SAP content, the same for everybody, and stays shared.
"""
import hashlib
import os
import re
import shutil
import threading
from pathlib import Path

import growactive_agent_kit as kit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = Path(os.environ["DATA_DIR"]) if os.environ.get("DATA_DIR") else None
TENANTS = (DATA or HERE) / "tenants"


def _tenant_dir() -> Path:
    tid = kit.caller().tenant_id
    if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", tid):   # zid is a GUID; never let it form a path
        raise ValueError("invalid tenant id")
    return TENANTS / tid


def tenant_dir() -> Path:
    """Folder of the caller's customer (multi) or the data folder (single)."""
    if not kit.MULTI:
        return DATA or HERE
    d = _tenant_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


class Workspace:
    def __init__(self, work: Path, out: Path):
        self.work, self.files, self.out = work, work / "files", out
        self.config_file = work / "config.json"
        for d in (self.work, self.files, self.out):
            d.mkdir(parents=True, exist_ok=True)
        self.job = {"state": "idle", "message": "", "result": None}
        self.lock = threading.Lock()
        self.det = {"sig": None, "items": [], "countries": [], "loading": False}

    def reset(self) -> None:
        """Start blank: no settings, no uploads."""
        self.config_file.unlink(missing_ok=True)
        shutil.rmtree(self.files, ignore_errors=True)
        self.files.mkdir(parents=True, exist_ok=True)
        (self.work / "extract_ids.json").unlink(missing_ok=True)


_single: Workspace | None = None
_spaces: dict[tuple[str, str], Workspace] = {}
_lock = threading.Lock()


def single() -> Workspace:
    global _single
    if _single is None:
        _single = Workspace(DATA / "workspace" if DATA else HERE / "workspace", DATA / "Output" if DATA else ROOT / "Output")
    return _single


def current() -> Workspace:
    """The caller's workspace. Multi: created blank on the user's first request after a pod start."""
    if not kit.MULTI:
        return single()
    c = kit.caller()
    key = (c.tenant_id, c.user)
    with _lock:
        ws = _spaces.get(key)
        if ws is None:
            base = _tenant_dir() / "users" / hashlib.sha256(c.user.encode()).hexdigest()[:24]
            ws = _spaces[key] = Workspace(base / "workspace", base / "Output")
            ws.reset()
        return ws

