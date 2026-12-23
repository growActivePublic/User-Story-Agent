"""Scope item and process data from the S4PC Brain (MCP server in the cluster).

Enabled when BRAIN_MCP_URL and BRAIN_API_KEY are set (Kyma: from the existing `brain-access` secret). Nothing returned
by Brain is stored; every run asks again. The per-country SAP test scripts are NOT in Brain (links only, behind an SAP
login) and keep coming from the local cache on the volume.

scope_item(sid) returns a record in the same shape as the old Process Navigator cache file, so the generator does not
care where it came from:  found, name, release, countries, description_text, flows[{name, activities[{name}]}]
plus source="brain" and a few extras (lob, applications, roles, requires).
"""
import json
import os
import re
import urllib.error
import urllib.request

URL = os.environ.get("BRAIN_MCP_URL", "")
KEY = os.environ.get("BRAIN_API_KEY", "")
ENABLED = bool(URL and KEY)
TIMEOUT = int(os.environ.get("BRAIN_TIMEOUT", "60"))


class BrainError(RuntimeError):
    """Brain could not be reached or answered with an error."""


class _Session:
    def __init__(self):
        self.sid, self.n = None, 0
        self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                 "clientInfo": {"name": "user-story-agent", "version": "1.0"}})
        self._rpc("notifications/initialized", notify=True)

    def _rpc(self, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self.n += 1
            body["id"] = self.n
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "x-api-key": KEY}
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                self.sid = r.headers.get("Mcp-Session-Id") or self.sid
                raw, ctype = r.read().decode("utf-8", "replace"), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            raise BrainError(f"Brain returned HTTP {e.code}") from None
        except Exception as e:
            raise BrainError(f"Brain not reachable ({type(e).__name__})") from None
        if notify or not raw.strip():
            return None
        if "text/event-stream" in ctype:
            msgs = [json.loads(l[5:]) for l in raw.splitlines() if l.startswith("data:") and l[5:].strip()]
            msgs = [m for m in msgs if m.get("id") == body.get("id")] or msgs
            res = msgs[-1] if msgs else {}
        else:
            res = json.loads(raw)
        if res.get("error"):
            raise BrainError(f"Brain error: {res['error'].get('message', res['error'])}")
        return res.get("result")

    def tool(self, name, args):
        res = self._rpc("tools/call", {"name": name, "arguments": args}) or {}
        if res.get("isError"):
            raise BrainError(f"Brain tool {name} failed: {str(res.get('content'))[:200]}")
        text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}


_FLOW = re.compile(r"^\d{2}\s*-\s*")


def _record(sid, item, proc):
    p = next((r for r in (proc.get("results") or []) if str(r.get("scope_item", "")).upper() == sid.upper()), {})
    found = bool(item.get("found")) or bool(p)
    lob = item.get("lines_of_business") or ([p["lob"]] if p.get("lob") else [])
    if not found:
        return {"scopeItemId": sid, "found": False, "source": "brain"}
    steps = [s for s in (p.get("steps") or []) if s]
    flows = list(dict.fromkeys(s for s in steps if _FLOW.match(s)))       # process diagrams, e.g. "03 - ... Parallel Ledger"
    acts = list(dict.fromkeys(s for s in steps if not _FLOW.match(s)))
    name = p.get("name") or f"{item.get('description') or sid} ({sid})"
    if not flows:   # Brain names process flows for only some scope items; use the process itself as the one flow
        flows = [re.sub(r"\s*\(%s\)\s*$" % sid, "", name)]
    caps = [c.get("business_capability") for c in (p.get("capabilities") or []) if c.get("business_capability")]
    roles = [r for r in (p.get("roles") or []) if r and not r.startswith(f"{sid} - ")]
    parts = [
        item.get("description") or re.sub(r"\s*\(%s\)\s*$" % sid, "", name),
        "Line of business: " + ", ".join(lob),
        "Business areas: " + ", ".join(item.get("business_areas") or []),
        "Business capabilities: " + ", ".join(dict.fromkeys(caps)),
        "Application component: " + (item.get("component") or ""),
        "Provisioning: " + (item.get("provisioning") or ""),
        "Requires scope items: " + ", ".join(item.get("required_scope_items") or []),
        "Required master data scope items: " + ", ".join(item.get("required_master_data") or []),
        "Fiori apps: " + ", ".join(p.get("applications") or []),
        "Roles: " + ", ".join(roles),
    ]
    desc = "\n".join(x for x in parts if x and not x.endswith(": "))
    return {
        "scopeItemId": sid, "found": True, "source": "brain", "name": name,
        "release": p.get("target_release") or "", "countries": None,           # Brain gives a count only, not the list
        "country_count": item.get("available_country_count"), "retired": bool(item.get("retired")),
        "description_text": desc,
        "flows": [{"name": f, "activities": []} for f in flows] + [{"name": None, "activities": [{"name": a} for a in acts]}],
        "lob": p.get("lob"), "applications": p.get("applications") or [], "roles": roles,
        "requires": item.get("required_scope_items") or [], "step_count": len(steps),
    }


def scope_items(sids):
    """{sid: record} for all scope items, using ONE Brain session. Raises BrainError if Brain cannot be used."""
    s = _Session()
    out = {}
    for sid in sids:
        item = s.tool("lookup_scope_item", {"scope_item_id": sid})
        proc = s.tool("get_scope_item_process", {"scope_item": sid, "with_steps": True, "limit": 3})
        out[sid] = _record(sid, item, proc)
    return out
