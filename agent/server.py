"""Local backend for the User Story Agent (runs on each user's own machine).

  python agent/server.py        ->  http://127.0.0.1:8000

Each user signs in to Claude (Claude Code login) and to SAP Process Navigator (Edge window) on their own
machine; nothing is shared between users.

TENANT_MODE=multi (GrowActive SaaS): one deployment serves many customers. Every /api/* request is checked by
growactive_agent_kit (token, company entitled, user has the role); each user of each customer gets their own
workspace (tenancy.py), run logs go to the customer's own HDI container, LLM usage to the provider's table.
"""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parent
DATA = Path(os.environ["DATA_DIR"]) if os.environ.get("DATA_DIR") else None   # set in Kyma: one mounted volume
CACHE = DATA / "cache" if DATA else HERE / "cache"   # SAP reference content, shared by everybody
REF = HERE / "reference"
UI_DIST = HERE / "ui" / "dist"
CACHE.mkdir(parents=True, exist_ok=True)

# Kyma: the image ships the Process Navigator extract as a seed; copy it onto the (empty) volume once.
_SEED = HERE / "cache"
if DATA and _SEED.is_dir() and not (CACHE / "scope_items").exists():
    shutil.copytree(_SEED, CACHE, dirs_exist_ok=True)

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

import growactive_agent_kit as kit
import audit
import build_plan
import hdi_log
import llm
import scope_detect
import tenancy

def _on_llm_call(rec: dict) -> None:
    """Every LLM call -> one row in the central LLM_GATEWAY_CALLS table and one line in this agent's run log (no-op without HDI)."""
    hdi_log.gateway_call(rec)   # single: shared LLM_GATEWAY_CALLS; multi: the provider's table, with the tenant
    if rec.get("run_id"):
        u = rec.get("usage") or {}
        ok = rec.get("status") == 200
        msg = (f"LLM call {'ok' if ok else 'failed'}: {rec.get('model') or 'default'} via {rec.get('origin')}, "
               f"{rec.get('duration_ms', 0)} ms, {u.get('input_tokens', 0)} in / {u.get('output_tokens', 0)} out tokens"
               + ("" if ok else f" (status {rec.get('status')}, {rec.get('error_type')})"))
        hdi_log.log(rec["run_id"], rec.get("user") or {}, "llm_call", msg, level="INFO" if ok else "WARN",
                    details={k: rec.get(k) for k in ("model", "model_family", "origin", "status", "error_type", "duration_ms",
                                                      "deployment_id", "resource_group", "usage")})


llm.on_call = _on_llm_call

app = FastAPI(title="User Story Agent")
if kit.MULTI:
    from growactive_agent_kit.fastapi import install
    install(app)   # /api/*: 401 without a valid token, 403 if the company is not entitled or the user lacks the role
EXTRACT_PROC = {"p": None}
ws = tenancy.current   # the caller's workspace: files, settings, outputs, running job

# slot -> (label, mandatory, multiple files)
SLOTS = {
    "workshop": ("Fit-to-Standard workshop notes / minutes / MoM", False, True),
    "kdd": ("KDD register", True, True),
    "gap": ("Gap / WRICEF list", False, True),
    "trace": ("Requirements traceability matrix", False, True),
    "l4": ("L4 plan", True, False),
    "bpd": ("BPD", True, True),
    "backlog": ("Product backlog", True, True),
    "other": ("Any other input", False, True),
    "template": ("Output template", False, False),
}
DEFAULT_CONFIG = dict(scope_added=[], scope_excluded=[], country_added=[], country_excluded=[], free_text="", output_mode="default", model="")


def read_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def config():
    return {**DEFAULT_CONFIG, **(read_json(ws().config_file, {}) or {})}


def parse_ids(text):
    return list(dict.fromkeys(t.upper() for t in re.split(r"[\s,;]+", text or "") if re.fullmatch(r"[0-9A-Za-z]{3}", t)))


def slot_files(slot):
    d = ws().files / slot
    return sorted([p for p in d.iterdir() if p.is_file()], key=lambda p: p.stat().st_mtime) if d.exists() else []


def files_info():
    return {k: dict(label=v[0], mandatory=v[1], multiple=v[2],
                    files=[dict(name=p.name, size=p.stat().st_size) for p in slot_files(k)]) for k, v in SLOTS.items()}


_claude = {"t": 0.0, "v": None}


def claude_cached(force=False):
    """llm.status() launches the CLI (slow) - cache it; refresh on demand or after 30 s."""
    if force or _claude["v"] is None or time.time() - _claude["t"] > 30:
        _claude["v"], _claude["t"] = llm.status(), time.time()
    return _claude["v"]


_models = {"list": [], "loading": False, "t": 0.0}


def models_cached():
    """Load the user's available models in the background (starting the CLI takes several seconds)."""
    if not claude_cached()["loggedIn"]:
        _models["list"] = []
    elif (not _models["list"] and time.time() - _models["t"] > 20 or time.time() - _models["t"] > 600) and not _models["loading"]:
        def work():
            try:
                _models["list"] = llm.models() or _models["list"]
            finally:
                _models.update(loading=False, t=time.time())
        _models["loading"] = True
        threading.Thread(target=work, daemon=True).start()
    ms = _models["list"]
    return dict(list=ms, best=llm.strongest(ms), loading=_models["loading"])


def _files_sig():
    return tuple((k, p.name, p.stat().st_size, int(p.stat().st_mtime)) for k in SLOTS if k != "template" for p in slot_files(k))


def detect_cached():
    """Scope items found in the uploaded files. Re-runs in the background whenever the uploads change."""
    sig = _files_sig()
    det, files = ws().det, {k: slot_files(k) for k in SLOTS}
    if sig != det["sig"] and not det["loading"]:
        det["loading"] = True

        def work():
            try:
                r = scope_detect.detect(files, REF / "SSCUI_List.xlsm", CACHE, REF / "countries.json") if sig else {}
            except Exception:
                r = {}
            det.update(items=r.get("scope", []), countries=r.get("countries", []), sig=sig, loading=False)
        threading.Thread(target=work, daemon=True).start()
    return dict(items=det["items"], countries=det["countries"], loading=det["loading"] or sig != det["sig"])


def effective_ids(cfg):
    """Detected scope item IDs the user has not deselected + IDs the user added."""
    off = set(cfg.get("scope_excluded") or [])
    return list(dict.fromkeys([d["id"] for d in ws().det["items"] if d["id"] not in off] + list(cfg.get("scope_added") or [])))


def effective_countries(cfg):
    off = set(cfg.get("country_excluded") or [])
    return list(dict.fromkeys([d["code"] for d in ws().det["countries"] if d["code"] not in off] + list(cfg.get("country_added") or [])))


_known = {"v": None}


def known_scope():
    if _known["v"] is None:
        _known["v"] = scope_detect.all_known(REF / "SSCUI_List.xlsm", CACHE)
    return _known["v"]


def extract_status():
    st = read_json(CACHE / "extract_status.json", {"state": "never", "message": ""})
    p = EXTRACT_PROC["p"]
    running = bool(p and p.poll() is None)
    if st.get("state") in ("waiting_login", "fetching", "downloading") and not running:
        st = dict(st, state="error", message="The extract process stopped unexpectedly.")
    return dict(status=st, meta=read_json(CACHE / "extract_meta.json"), running=running,
                disabled=bool(os.environ.get("DISABLE_EXTRACT")))   # Kyma: no interactive SAP refresh, hide the card


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/state")
def state():
    cfg = config()
    return dict(config=cfg, scope_ids=effective_ids(cfg), country_ids=effective_countries(cfg), known_scope=known_scope(), detected=detect_cached(), files=files_info(), claude=claude_cached(), models=models_cached(), extract=extract_status(),
                job=ws().job, countries=read_json(REF / "countries.json", []))


# ---------------------------------------------------------------- Claude login
@app.get("/api/claude/status")
def claude_status():
    return claude_cached(force=True)


@app.post("/api/claude/login")
def claude_login():
    try:
        llm.login()
        return {"started": True, "message": "A browser tab opened - finish signing in to Claude, then press Check."}
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------- config + files
@app.post("/api/config")
def set_config(payload: dict):
    cfg = config()
    for k in DEFAULT_CONFIG:
        if k in payload:
            cfg[k] = payload[k]
    ws().config_file.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg


@app.post("/api/files/{slot}")
async def upload(slot: str, file: UploadFile = File(...)):
    if slot not in SLOTS:
        raise HTTPException(404, "unknown slot")
    d = ws().files / slot
    d.mkdir(exist_ok=True)
    if not SLOTS[slot][2]:
        for p in d.iterdir():
            p.unlink()
    name = re.sub(r"[^\w.\- ()]", "_", Path(file.filename).name)
    (d / name).write_bytes(await file.read())
    return files_info()[slot]


@app.delete("/api/files/{slot}/{name}")
def delete_file(slot: str, name: str):
    files = ws().files
    p = (files / slot / name).resolve()
    if slot not in SLOTS or p.parent != (files / slot).resolve() or not p.exists():
        raise HTTPException(404, "not found")
    for _ in range(20):   # a background read may still hold the file for a moment (Windows)
        try:
            p.unlink()
            break
        except PermissionError:
            time.sleep(0.25)
    else:
        raise HTTPException(409, "The file is still in use - try again in a few seconds.")
    return files_info()[slot]


@app.get("/api/template/sample")
def sample_template():
    p = ROOT / "SAP_S4HANA_Public_Cloud_L4_Plan_and_User_Stories_Sample.xlsx"
    if not p.exists():
        raise HTTPException(404, "sample missing")
    return FileResponse(p, filename=p.name)


@app.post("/api/template/analyze")
def analyze_template():
    """Let Claude (or the keyword fallback) read the uploaded output template and show how it will be filled."""
    fs = slot_files("template")
    if not fs:
        raise HTTPException(400, "Upload an output template first.")
    import export_template
    log = []
    use = claude_cached(force=True)["loggedIn"]
    try:
        m, _, cached = export_template.get_mapping(fs[0], use, None, log, force=True)
    except Exception as e:
        raise HTTPException(400, str(e))
    return dict(mapping=m, notes=log, by_claude=use)


# ---------------------------------------------------------------- Process Navigator extract
@app.get("/api/extract/status")
def get_extract_status():
    return extract_status()


@app.post("/api/extract/refresh")
def refresh():
    if os.environ.get("DISABLE_EXTRACT"):
        raise HTTPException(501, "Process Navigator refresh needs an interactive SAP sign-in and is disabled on this server. Use the cached extract.")
    p = EXTRACT_PROC["p"]
    if p and p.poll() is None:
        raise HTTPException(409, "An extract is already running.")
    cfg = config()
    ids = effective_ids(cfg)
    if not ids:
        raise HTTPException(400, "Select or enter scope item IDs first (the refresh covers the IDs you entered).")
    idf = ws().work / "extract_ids.json"
    idf.write_text(json.dumps(ids))
    cmd = [sys.executable, "-I", str(HERE / "extract_process_navigator.py"), "--ids-file", str(idf),
           "--countries", ",".join(effective_countries(cfg) or ["US"]), "--force"]
    EXTRACT_PROC["p"] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    (CACHE / "extract_status.json").write_text(json.dumps(dict(state="waiting_login", message="Starting - an Edge window will open for SAP sign-in.", done=0, total=len(ids))))
    return dict(started=True, scope_items=len(ids))


# ---------------------------------------------------------------- generate
def run_job(cfg_run, audit_id, hrun, job):
    rid, user = hrun["run_id"], hrun["user"]

    def say(m):
        job["message"] = m
        hdi_log.log(rid, user, "progress", str(m))
    llm.usage_reset(dict(user=user, run_id=rid))
    try:
        res = build_plan.generate(cfg_run, say)
        res["file"] = Path(cfg_run["out"]).name
        job.update(state="done", message="Done", result=res)
        _audit_finish(audit_id, "done", output_file=res["file"], used_llm=res.get("used_llm"))
        usage = llm.usage_snapshot()
        summary = (f"{res.get('stories', 0)} user stories, {res.get('rows', 0)} rows for {res.get('scope_items', 0)} scope items "
                   f"({', '.join(cfg_run['countries'])})")
        hdi_log.log(rid, user, "finish", "Done: " + summary, details=dict(file=res["file"], usage=usage, used_llm=res.get("used_llm")))
        hdi_log.audit(rid, user, hrun["started"], "success", usage, summary)
        kit.run_end(rid, "success")
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        job.update(state="error", message=err, result=dict(trace=traceback.format_exc()[-1500:]))
        _audit_finish(audit_id, "error", error=err)
        usage = llm.usage_snapshot()
        hdi_log.log(rid, user, "finish", err, level="ERROR", details=dict(trace=traceback.format_exc()[-3000:], usage=usage))
        hdi_log.audit(rid, user, hrun["started"], "error", usage, err)
        kit.run_end(rid, "error", error_type=type(e).__name__, error_message=err)


def _audit_finish(audit_id, status, **kw):
    try:   # the audit log must never break a run
        audit.finish(audit_id, status, llm.usage_snapshot(), **kw)
    except Exception:
        traceback.print_exc()


@app.get("/api/audit")
def audit_rows(limit: int = 500):
    return dict(rows=audit.rows(min(max(limit, 1), 5000)))


@app.get("/api/audit.csv")
def audit_csv():
    return Response(audit.csv_text(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="agent_audit_log.csv"'})


@app.get("/api/me")
def me(request: Request):
    """Signed-in user from the forwarded login token (shown in the shell bar)."""
    if kit.MULTI and kit.caller_or_none() is not None:
        c = kit.caller()
        return dict(audit.user_from_auth(request.headers.get("authorization")), tenant=c.subdomain or c.tenant_id)
    return audit.user_from_auth(request.headers.get("authorization"))


@app.get("/api/logs/runs")
def log_runs(limit: int = 100):
    if not hdi_log.ENABLED:
        return dict(enabled=False, rows=[])
    try:
        return dict(enabled=True, rows=hdi_log.runs(min(max(limit, 1), 1000)))
    except Exception as e:
        raise HTTPException(502, f"Could not read the run logs from HDI: {type(e).__name__}")


@app.get("/api/logs/runs/{run_id}")
def log_lines(run_id: str):
    if not hdi_log.ENABLED:
        return dict(enabled=False, rows=[])
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", run_id):
        raise HTTPException(400, "invalid run id")
    try:
        return dict(enabled=True, rows=hdi_log.lines(run_id))
    except Exception as e:
        raise HTTPException(502, f"Could not read the run log from HDI: {type(e).__name__}")


@app.post("/api/generate")
def generate(request: Request, payload: dict | None = None):
    payload = payload or {}
    cfg = config()
    ids = effective_ids(cfg)
    problems = []
    if detect_cached()["loading"]:
        raise HTTPException(400, "Still detecting scope items in your files - try again in a moment.")
    if not ids:
        problems.append("scope item IDs")
    countries = effective_countries(cfg)
    if not countries:
        problems.append("at least one country")
    problems += [v[0] for k, v in SLOTS.items() if v[1] and not slot_files(k)]
    if cfg["output_mode"] == "template" and not slot_files("template"):
        problems.append("output template (or choose the sample format)")
    if problems:
        raise HTTPException(400, "Still needed: " + "; ".join(problems))
    ms = models_cached()
    chosen = cfg.get("model") or ""
    model = chosen if chosen in [m["value"] for m in ms["list"]] else ms["best"]   # blank = strongest available
    if model == "default":
        model = None
    tmpl = slot_files("template")[0] if cfg["output_mode"] == "template" else None
    ext = tmpl.suffix if tmpl else ".xlsx"
    name = f"SAP_S4HANA_Public_Cloud_L4_Plan_and_User_Stories_{dt.datetime.now():%Y%m%d_%H%M%S}{ext}"
    run = dict(scope_ids=ids, countries=countries, free_text=cfg["free_text"], use_llm=payload.get("use_claude", True), model=model,
               files={k: [str(p) for p in slot_files(k)] for k in SLOTS if k != "template"},
               l4=str(slot_files("l4")[0]), sscui=str(REF / "SSCUI_List.xlsm"), out=str(ws().out / name),
               output=dict(mode="template", template=str(tmpl)) if tmpl else dict(mode="default"))
    w = ws()
    with w.lock:
        if w.job["state"] == "running":
            raise HTTPException(409, "A generation is already running.")
        w.job.update(state="running", message="Starting", result=None)
    user = audit.user_from_auth(request.headers.get("authorization"))
    if kit.MULTI:
        try:
            kit.quota_check()   # the company's monthly AI budget (block mode)
        except kit.QuotaExceeded as e:
            with w.lock:
                w.job.update(state="idle", message="")
            raise HTTPException(429, str(e))
    try:
        audit_id = audit.start(user, ids, countries, run["use_llm"])
    except Exception:
        traceback.print_exc()
        audit_id = 0
    hrun = dict(run_id=str(uuid.uuid4()), user=user, started=dt.datetime.now(dt.timezone.utc).replace(tzinfo=None))
    hdi_log.log(hrun["run_id"], user, "start", f"Run started: {len(ids)} scope items, countries {', '.join(countries)}",
                details=dict(scope_items=ids, countries=countries, model=model, use_llm=run["use_llm"],
                             output_mode=run["output"]["mode"],
                             files={k: [Path(p).name for p in v] for k, v in run["files"].items()}))
    kit.run_start(hrun["run_id"])   # launchpad run history (customer) + content-free metering (provider)
    kit.run_in_thread(run_job, run, audit_id, hrun, w.job, name="generate")   # keeps the tenant/user in the worker
    return {"started": True}


@app.get("/api/generate/status")
def generate_status():
    return ws().job


@app.get("/api/download/{name}")
def download(name: str):
    out = ws().out
    p = (out / name).resolve()
    if p.parent != out.resolve() or not p.exists():
        raise HTTPException(404, "not found")
    return FileResponse(p, filename=p.name)


if UI_DIST.exists():
    app.mount("/", StaticFiles(directory=UI_DIST, html=True), name="ui")

def reset_workspace():
    """Every launch starts blank: no scope IDs, countries, uploads, free text or stale status messages.
    Multi: each user's workspace is reset when it is first used after the start (tenancy.current)."""
    if not kit.MULTI:
        tenancy.single().reset()
    (CACHE / "extract_status.json").unlink(missing_ok=True)


if __name__ == "__main__":
    reset_workspace()
    audit.init()
    tenancy.start_sweeper()   # SaaS: delete the files of unsubscribed customers
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", 8000))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"User Story Agent running at http://{host}:{port}  (Ctrl+C to stop)")
    uvicorn.run(app, host=host, port=port, log_level="warning")
