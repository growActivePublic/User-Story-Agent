"""Read BTP service bindings mounted by the SAP BTP service operator under SERVICE_BINDING_ROOT (default /bindings).

Each binding is a folder; each credential is a file (`clientid`, `url`, ...). If the secret was created with a single
`credentials` key instead, that JSON is used.
"""
import json
import os
from functools import lru_cache
from pathlib import Path

ROOT = Path(os.environ.get("SERVICE_BINDING_ROOT", "/bindings"))


@lru_cache(maxsize=None)
def binding(name: str) -> dict:
    d = ROOT / name
    if not d.is_dir():
        raise RuntimeError(f"Service binding '{name}' is not mounted at {d}")
    single = d / "credentials"
    if single.is_file():
        return json.loads(single.read_text(encoding="utf-8"))
    out = {}
    for f in d.iterdir():
        if f.is_file() and not f.name.startswith("."):
            v = f.read_text(encoding="utf-8").strip()
            try:
                out[f.name] = json.loads(v) if v[:1] in "{[" else v
            except json.JSONDecodeError:
                out[f.name] = v
    return out
