"""Deploy this agent's HDI artifacts (db/src/*) into a SHARED HDI container.

The container (growactive-tools-hdi) also holds other apps' objects, e.g. AGENT_AUDIT_LOG, which is owned by the
sap-cra deployer. So this script does NOT use @sap/hdi-deploy: it writes and makes ONLY the files in db/src through
the HDI container API, and never undeploys or touches any other file. The shared .hdiconfig / .hdinamespace already
in the container are used as they are.

Run inside the cluster with the HDI binding mounted (see k8s/hdi-deploy-job.yaml):
    python db/hdi_deploy.py
"""
import json
import os
import sys
from pathlib import Path

from hdbcli import dbapi

SRC = Path(__file__).resolve().parent / "src"
SHARED = {".hdiconfig", ".hdinamespace"}          # owned by the container's main deployer: never overwrite


def main() -> int:
    creds = json.loads(Path(os.environ.get("HDI_CREDENTIALS_FILE", "/etc/hdi/credentials")).read_text())
    files = sorted(p for p in SRC.iterdir() if p.is_file() and p.name not in SHARED)
    if not files:
        print("nothing to deploy")
        return 0
    paths = [f"src/{p.name}" for p in files]
    print("deploying:", ", ".join(paths))

    con = dbapi.connect(address=creds["host"], port=int(creds["port"]), user=creds["hdi_user"],
                        password=creds["hdi_password"], encrypt=True, sslValidateCertificate=True)
    cur = con.cursor()
    di = f'"{creds["schema"]}#DI"'

    def messages(step: str) -> bool:
        """Print the HDI messages of the last call; True if there was an error."""
        bad = False
        while True:
            try:
                rows = cur.fetchall()
                cols = [d[0] for d in cur.description or []]
            except Exception:
                rows, cols = [], []
            if "SEVERITY" in cols:
                for r in rows:
                    m = dict(zip(cols, r))
                    if m.get("MESSAGE"):
                        print(f"  [{step}] {m['SEVERITY']}: {m['MESSAGE']}")
                    bad |= str(m.get("SEVERITY")) == "ERROR"
            if not cur.nextset():
                return bad

    cur.execute("CREATE LOCAL TEMPORARY COLUMN TABLE #FILES LIKE _SYS_DI.TT_FILESFOLDERS_CONTENT")
    for path, p in zip(paths, files):
        cur.execute("INSERT INTO #FILES (PATH, CONTENT) VALUES (?, ?)", (path, p.read_bytes()))
    cur.execute(f"CALL {di}.WRITE(#FILES, _SYS_DI.T_NO_PARAMETERS, ?, ?, ?)")
    if messages("write"):
        return 1

    cur.execute("CREATE LOCAL TEMPORARY COLUMN TABLE #DEPLOY LIKE _SYS_DI.TT_FILESFOLDERS")
    cur.execute("CREATE LOCAL TEMPORARY COLUMN TABLE #UNDEPLOY LIKE _SYS_DI.TT_FILESFOLDERS")   # stays empty
    for path in paths:
        cur.execute("INSERT INTO #DEPLOY (PATH) VALUES (?)", (path,))
    cur.execute(f"CALL {di}.MAKE(#DEPLOY, #UNDEPLOY, _SYS_DI.T_NO_FILESFOLDERS_PARAMETERS, _SYS_DI.T_NO_PARAMETERS, ?, ?, ?)")
    failed = messages("make")
    con.close()
    print("FAILED" if failed else "OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
