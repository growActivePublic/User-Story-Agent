"""Claude access through the user's own Claude Code login (no API key).

Uses the Claude Agent SDK, which drives the Claude Code CLI bundled with it. Each user signs in once
(`claude auth login`, also available as a button in the app) and calls then run under that login.
Tools are disabled: Claude is only used as a text/JSON generator.
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
from pathlib import Path

import claude_agent_sdk as sdk
from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock, query

_BUNDLED = Path(sdk.__file__).parent / "_bundled"
CLI = next((p for p in (_BUNDLED / "claude.exe", _BUNDLED / "claude") if p.exists()), None)
NOFLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---- SAP AI Core / Generative AI Hub (Claude deployed in AI Core). Enabled when the service-key values are set.
def _load_key_file() -> None:
    """Kyma: the existing `aicore-key` secret is mounted as a file (AICORE_KEY_FILE) holding the AI Core service key JSON."""
    f = os.environ.get("AICORE_KEY_FILE")
    if not f or not Path(f).is_file():
        return
    k = json.loads(Path(f).read_text(encoding="utf-8"))
    for env, val in (("AICORE_AUTH_URL", k.get("url")), ("AICORE_CLIENT_ID", k.get("clientid")),
                     ("AICORE_CLIENT_SECRET", k.get("clientsecret")),
                     ("AICORE_BASE_URL", (k.get("serviceurls") or {}).get("AI_API_URL"))):
        if val:
            os.environ.setdefault(env, val)


_load_key_file()
AICORE = bool(os.environ.get("AICORE_CLIENT_ID") and os.environ.get("AICORE_BASE_URL"))
_tok = {"v": None, "exp": 0.0}
SYSTEM = "You are a precise SAP S/4HANA implementation assistant. Output only what is asked, with no preamble."


def _aicore_call(method: str, path: str, body: dict | None = None, timeout: int = 60) -> dict:
    if time.time() > _tok["exp"] - 60:
        data = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": os.environ["AICORE_CLIENT_ID"],
                                       "client_secret": os.environ["AICORE_CLIENT_SECRET"]}).encode()
        url = os.environ["AICORE_AUTH_URL"].rstrip("/") + "/oauth/token"
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as r:
            t = json.load(r)
        _tok.update(v=t["access_token"], exp=time.time() + int(t.get("expires_in", 600)))
    req = urllib.request.Request(os.environ["AICORE_BASE_URL"].rstrip("/") + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + _tok["v"], "Content-Type": "application/json",
                                          "AI-Resource-Group": os.environ.get("AICORE_RESOURCE_GROUP", "default")})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"AI Core {e.code}: {e.read().decode(errors='replace')[:500]}")


def _aicore_models() -> list:
    """Running Claude deployments in the resource group: [{'value': deployment id, 'label': model name}]."""
    out = []
    for d in _aicore_call("GET", "/v2/lm/deployments?status=RUNNING").get("resources", []):
        name = (((d.get("details") or {}).get("resources") or {}).get("backendDetails") or {}).get("model", {}).get("name", "")
        if "claude" in name.lower() or "anthropic" in name.lower():
            out.append(dict(value=d["id"], label=name))
    return out


def _aicore_ask(prompt: str, model: str | None, timeout: int) -> str:
    dep = model or os.environ.get("AICORE_DEPLOYMENT_ID")
    if not dep:
        ms = _aicore_models()
        if not ms:
            raise RuntimeError("No running Claude deployment found in AI Core - set AICORE_DEPLOYMENT_ID.")
        dep = (strongest(ms) or ms[0]["value"])
    # Anthropic models in AI Core use the Bedrock "invoke" payload.
    r = _aicore_call("POST", f"/v2/inference/deployments/{dep}/invoke", {
        "anthropic_version": "bedrock-2023-05-31", "max_tokens": int(os.environ.get("AICORE_MAX_TOKENS", 16000)),
        "system": SYSTEM, "messages": [{"role": "user", "content": prompt}]}, timeout)
    return "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")


API_KEY = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))   # headless / Kyma mode


def status() -> dict:
    """{'loggedIn': bool, 'detail': str}"""
    if AICORE:
        try:
            _aicore_call("GET", "/v2/lm/deployments?top=1", timeout=20)
            return {"loggedIn": True, "detail": "Connected to SAP AI Core (Generative AI Hub)."}
        except Exception as e:
            return {"loggedIn": False, "detail": f"SAP AI Core not reachable: {e}"}
    if API_KEY:   # the bundled CLI authenticates from the environment - no interactive login needed
        return {"loggedIn": True, "detail": "Using the Anthropic API key configured on the server."}
    if CLI is None:
        return {"loggedIn": False, "detail": "Bundled Claude Code CLI not found - reinstall claude-agent-sdk."}
    try:
        r = subprocess.run([str(CLI), "auth", "status"], capture_output=True, text=True, timeout=30, creationflags=NOFLAGS)
        d = json.loads(r.stdout)
        who = d.get("email") or d.get("account") or d.get("authMethod")
        return {"loggedIn": bool(d.get("loggedIn")), "detail": f"Signed in ({who})" if d.get("loggedIn") else "Not signed in to Claude."}
    except Exception as e:
        return {"loggedIn": False, "detail": f"Could not check Claude login: {e}"}


async def _models() -> list:
    from claude_agent_sdk import ClaudeSDKClient
    async with ClaudeSDKClient(ClaudeAgentOptions(tools=[], allowed_tools=[], setting_sources=[])) as c:
        info = await c.get_server_info() or {}
    return [dict(value=m["value"], label=m.get("displayName") or m["value"]) for m in info.get("models", []) if m.get("value")]


def models(timeout: int = 60) -> list:
    """Models offered to the signed-in user's own Claude login: [{'value', 'label'}] (empty if unavailable)."""
    if AICORE:
        try:
            return _aicore_models()
        except Exception:
            return []
    if API_KEY:
        return [dict(value=v, label=v.capitalize()) for v in os.environ.get("CLAUDE_MODELS", "opus,sonnet,haiku").split(",") if v.strip()]
    try:
        return asyncio.run(asyncio.wait_for(_models(), timeout))
    except Exception:
        return []


def strongest(ms: list) -> str | None:
    """Best choice for quality: the 'opus' alias (always the latest Opus), else the first Opus, else None (= account default)."""
    if AICORE:
        return next((m["value"] for m in ms if "opus" in m["label"].lower()), None)
    vals = [m["value"] for m in ms]
    if "opus" in vals:
        return "opus"
    return next((v for v in vals if "opus" in v), None)


def login() -> None:
    """Start the browser sign-in flow (returns immediately; the user completes it in the browser)."""
    if AICORE or API_KEY:
        return
    if CLI is None:
        raise RuntimeError("Bundled Claude Code CLI not found.")
    subprocess.Popen([str(CLI), "auth", "login"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=NOFLAGS)


async def _ask(prompt: str, model: str | None) -> str:
    opts = ClaudeAgentOptions(
        max_turns=1, tools=[], allowed_tools=[], setting_sources=[], model=model,
        system_prompt=SYSTEM)
    text, err = [], None
    async for m in query(prompt=prompt, options=opts):
        if isinstance(m, AssistantMessage):
            text += [b.text for b in m.content if isinstance(b, TextBlock)]
        elif isinstance(m, ResultMessage) and m.is_error:
            err = getattr(m, "result", None) or "Claude returned an error"
    if err and not text:
        raise RuntimeError(err)
    return "".join(text)


def ask(prompt: str, model: str | None = None, timeout: int = 240) -> str:
    if AICORE:
        return _aicore_ask(prompt, model, timeout)
    return asyncio.run(asyncio.wait_for(_ask(prompt, model), timeout))


def _parse_json(t: str) -> dict:
    """First JSON object in the text; tolerates preamble, code fences, // comments and trailing commas."""
    t = t.replace("```json", "").replace("```", "")
    start = t.index("{")
    try:
        return json.JSONDecoder().raw_decode(t[start:])[0]
    except json.JSONDecodeError:
        cleaned = re.sub(r"(?m)^\s*//.*$", "", t[start:])
        cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
        return json.JSONDecoder().raw_decode(cleaned)[0]


def ask_json(prompt: str, model: str | None = None) -> dict:
    t = ask(prompt, model)
    try:
        return _parse_json(t)
    except Exception as e:
        retry = (prompt + "\n\nYour previous reply was not valid JSON (" + str(e) + "). Reply again with ONLY one valid JSON object: "
                 "no comments, no trailing commas, no text outside the braces.")
        return _parse_json(ask(retry, model))


if __name__ == "__main__":
    print(status())
    if "--test" in sys.argv:
        print(ask_json('Return {"ok": true}'))
