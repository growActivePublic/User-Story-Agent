# AI Agent Platform on SAP BTP Kyma: Deployment Architecture

**Scope:** how 50+ AI agents (Python or Node.js) are deployed, secured, exposed, logged and audited on SAP BTP, and where their documents are stored. It covers deployment and runtime only, not how each agent works internally.

**Reference implementation:** the *User Story Agent* in this repo (`k8s/`, `agent/`) is the first agent built this way.

**Cluster:** `a0967b4.kyma.ondemand.com`, namespace **`s4pc`**

---

## 1. Principles

| # | Principle | What it means in practice |
|---|-----------|---------------------------|
| 1 | **One of each shared service** | 1 Kyma namespace, 1 approuter, 1 XSUAA instance, 1 AI Core service key, 1 HDI container, 1 Object Store, 1 Cloud Logging instance, 1 Malware Scanning instance, 1 Brain. 50 agents reuse them. |
| 2 | **Agents carry no secrets of their own** | Every agent mounts the *same* existing secrets read-only. No per-agent XSUAA, AI Core key, DB user or bucket. |
| 3 | **Agents are private** | No agent has a public URL. The only public entry is the approuter, and network policies enforce this. |
| 4 | **Login once** | Users sign in once (XSUAA via the approuter), and every Work Zone tile reuses that session. |
| 5 | **All LLM calls go to SAP AI Core with the shared `aicore-key`** | Agents call AI Core directly through the agent-kit client. There is no other path to an LLM. |
| 6 | **Every run is audited, consumption comes from the audit tables** | The agent-kit counts the tokens AI Core returns on every call and writes them per run to the central audit table in HDI. Total consumption and cost are calculated **only** from these tables (§7.4). |
| 7 | **Documents live in Object Store, not in pods** | Uploaded inputs and generated outputs are stored in the shared SAP Object Store bucket. Users can download the files of their previous runs from every agent (§8B). |
| 8 | **Two log layers** | Business logs go to the `AGENT_LOG` table in HDI. All technical logs (stdout) also go to SAP Cloud Logging (§7.5). |
| 9 | **No unscanned file is ever processed** | Every file a user uploads is sent to the **SAP Malware Scanning service** first. Only files that come back clean are stored in Object Store, parsed or sent to an LLM (§8A). |
| 10 | **Language-neutral contract** | Python and Node.js agents follow the same small runtime contract (§6), so platform tooling treats them the same way. |
| 11 | **Onboarding is configuration, not code** | Adding agent #51 means one image, one manifest from the template, one approuter route and one Work Zone tile. |

---

## 2. Component overview

```mermaid
flowchart TB
  subgraph USERS["Users"]
    U["Business user<br/>(browser)"]
  end

  subgraph BTP["SAP BTP Subaccount"]
    WZ["SAP Build Work Zone<br/>1 site · 50 tiles<br/>(1 tile per agent)"]
    XSUAA["XSUAA<br/>agent-platform-xsuaa<br/>(1 instance)"]
    AIC["SAP AI Core<br/>Generative AI Hub<br/>Claude Opus / Sonnet / Haiku<br/>Titan embeddings"]
    HANA[("SAP HANA Cloud<br/>HDI container<br/>agent-platform-hdi")]
    OS[("SAP Object Store<br/>agent-platform-objectstore<br/>(1 bucket)")]
    CL["SAP Cloud Logging<br/>agent-platform-cloud-logging<br/>(OpenSearch Dashboards)"]
    MWS["SAP Malware Scanning<br/>service<br/>(1 instance)"]
  end

  subgraph KYMA["Kyma runtime · namespace s4pc"]
    GW["Istio ingress gateway<br/>APIRule: agents.a0967b4…"]
    AR["agent-approuter<br/>(1 shared approuter)"]

    subgraph AGENTS["Agents (private, 1 Deployment each)"]
      direction LR
      A1["user-story-agent<br/>Python"]
      A2["agent-02<br/>Node.js"]
      A3["agent-…<br/>Python / Node.js"]
      A50["agent-50"]
    end

    BRAIN["brain<br/>SAP knowledge base<br/>MCP :3002"]
    TEL["Telemetry module<br/>LogPipeline"]
    REG[("Internal registry<br/>docker-registry")]
    SEC{{"Shared secrets<br/>agent-platform-xsuaa · aicore-key · agent-platform-hdi<br/>agent-platform-objectstore · agent-platform-malware"}}
  end

  U -->|HTTPS| WZ
  WZ -->|iframe / URL tile| GW
  GW --> AR
  AR <-->|OAuth2 login| XSUAA
  AR -->|"/{agent}/* + user JWT"| AGENTS
  AGENTS -->|"LLM calls<br/>(aicore-key, OAuth)"| AIC
  AGENTS -->|knowledge lookup| BRAIN
  AGENTS -->|SQL| HANA
  AGENTS -->|S3| OS
  AGENTS -->|mTLS| MWS
  BRAIN -->|embeddings| AIC
  AGENTS -.->|stdout| TEL
  TEL -->|"OTLP (mTLS)"| CL
  REG -.->|images| AGENTS
  SEC -.->|mounted read-only by all pods| AGENTS
```

### 2.1 Component catalogue

| Component | Kind | Count | Owner | Purpose |
|-----------|------|-------|-------|---------|
| Build Work Zone site | BTP SaaS | 1 site, 50 tiles | Platform | Single launchpad. Each tile opens `https://agents.a0967b4.kyma.ondemand.com/<agent>/`. |
| `agent-approuter` | Deployment + Service + APIRule | 1 | Platform | XSUAA login, session, path routing to agents, CSP / cookie settings for Work Zone embedding. |
| `agent-platform-xsuaa` | BTP ServiceInstance + ServiceBinding | 1 | Platform | Identity and authorization for all agents (scopes and role collections). |
| `aicore-key` | Secret (AI Core service key) | 1 | Platform | The only access to LLMs. Mounted read-only by every agent and by `brain`. |
| `brain` | Deployment + Service | 1 | Platform | Shared SAP knowledge (MCP over HTTP), hybrid search with Titan embeddings. |
| `agent-platform-hdi` | BTP ServiceInstance (`hana` / `hdi-shared`) + binding | 1 | Platform | Central audit tables, agent-specific log table and the index of stored files. |
| `agent-platform-objectstore` | BTP ServiceInstance (`objectstore`) + binding | 1 | Platform | One S3 bucket for every agent's uploaded and generated documents (§8B). |
| `agent-platform-cloud-logging` | BTP ServiceInstance (`cloud-logging`) + binding | 1 | Platform | Search, dashboards and alerts on the technical logs of all agents (§7.5). |
| Telemetry `LogPipeline` | Kyma Telemetry module resource | 1 | Platform | Ships the stdout of every pod in `s4pc` to Cloud Logging. |
| `agent-platform-malware` | BTP ServiceInstance (SAP Malware Scanning service) + binding | 1 | Platform | Scans every uploaded file before an agent reads or stores it (§8A). |
| Agent `<name>` | Deployment + Service | 50 | Agent team | The agent itself (UI + API), Python or Node.js. Stateless: files in Object Store, data in HDI. |
| Internal registry | Kyma Docker Registry module | 1 | Platform | Stores agent images. Built inside the cluster with kaniko (`k8s/build-image.ps1`). |

---

## 3. Request flow (one agent run)

**How tokens are counted:** every AI Core response contains the token usage of that call. The agent-kit adds these up per run and per model and writes them to the audit tables when the run ends, so the audit tables are the single source for consumption (§7.4).

**Logs:** all stdout written by the agent during these steps is shipped to SAP Cloud Logging by the Telemetry module. The agent does not call Cloud Logging itself.

```mermaid
sequenceDiagram
  autonumber
  actor User
  participant WZ as Build Work Zone
  participant AR as agent-approuter
  participant X as XSUAA
  participant AG as Agent (e.g. user-story-agent)
  participant MS as Malware Scanning
  participant OS as Object Store
  participant AI as SAP AI Core
  participant BR as brain (MCP)
  participant DB as HDI container

  User->>WZ: open tile "User Story Agent"
  WZ->>AR: GET /user-story-agent/ (iframe)
  AR->>X: no session → OAuth2 authorize
  X-->>AR: auth code → JWT (scopes, user, email)
  AR->>AG: GET / (prefix stripped) + Authorization: Bearer JWT
  AG-->>User: agent UI incl. "Last runs"
  User->>AR: POST /user-story-agent/api/files/kdd (upload)
  AR->>AG: file + JWT
  AG->>MS: POST /scan (raw bytes, mTLS)
  MS-->>AG: malwareDetected, encryptedContentDetected, SHA256
  alt clean
    AG->>OS: PUT object (input)
    AG->>DB: INSERT AGENT_RUN_FILE (key, SHA256, CLEAN)
  else malware or unscannable
    AG->>AG: delete from quarantine
    AG->>DB: AGENT_LOG + AGENT_AUDIT_LOG "Upload rejected: …"
    AG-->>User: 422 file rejected
  end
  User->>AR: POST /user-story-agent/api/generate
  AR->>AG: POST /api/generate + JWT
  AG->>AG: validate JWT (xssec), read user, start run (run id)
  AG->>DB: INSERT AGENT_AUDIT_LOG (STATUS=RUNNING)
  AG->>BR: search SAP knowledge (optional)
  loop each LLM call
    AG->>AI: POST /v2/inference/deployments/{id}/invoke (OAuth token from aicore-key)
    AI-->>AG: completion + usage (input/output tokens)
  end
  AG->>OS: PUT object (output)
  AG->>DB: AGENT_LOG rows, AGENT_RUN_FILE (output), AGENT_AUDIT_USAGE (per model)
  AG->>DB: UPDATE AGENT_AUDIT_LOG (status, model, tokens, message)
  AG-->>User: result + download link
  User->>AR: GET /user-story-agent/api/runs/{run}/files/{file}
  AR->>AG: request + JWT
  AG->>DB: check the file belongs to this user and agent
  AG->>OS: GET object
  AG-->>User: file (streamed)
```

---

## 4. Identity and access (1 XSUAA, 50 agents)

### 4.1 XSUAA design

One instance, `agent-platform-xsuaa` (`xsappname: agent-platform`, plan `application`), declared as a Kyma `ServiceInstance` in `k8s/approuter/approuter.yaml`.

| Artifact | Value | Notes |
|----------|-------|-------|
| Base scope | `$XSAPPNAME.User` | Access to the platform. Today every route requires it. |
| Per-agent scope (optional) | `$XSAPPNAME.<AgentName>` e.g. `$XSAPPNAME.UserStoryAgent` | Add when an agent must be restricted to specific users. |
| Admin scope | `$XSAPPNAME.Admin` | Read access to all audit rows and all stored files, platform admin UI. |
| Role collections | `Agent Platform User`, `Agent Platform Admin`, optional `Agent – <Name>` | Assigned in BTP cockpit (or via IdP groups). |
| Redirect URI | `https://agents.a0967b4.kyma.ondemand.com/**` | One host, so one redirect URI for all 50 agents. |

Adding a per-agent scope is a change to the `ServiceInstance` parameters (`kubectl apply`), plus `"scope": "$XSAPPNAME.<AgentName>"` on that agent's route.

### 4.2 Token propagation

* The approuter destination for each agent sets **`forwardAuthToken: true`**, so the agent receives `Authorization: Bearer <JWT>`.
* Agents **validate** the JWT with the shared XSUAA binding (mounted read-only), using `@sap/xssec` (Node.js) or `sap-xssec` (Python). They then read `user_name`, `email`, `given_name`, `family_name` and `scope`.
* Defence in depth: the network policy only allows traffic from the approuter, so an unvalidated header can never reach an agent from outside.

> **Current state:** the User Story Agent decodes the JWT without validating it (it relies on the network policy). Target: validate with `sap-xssec`. See §11.

---

## 5. Routing (1 approuter, 50 agents)

### 5.1 URL scheme

```
https://agents.a0967b4.kyma.ondemand.com/<agent-name>/        → http://<agent-name>.s4pc.svc.cluster.local:<port>/
https://agents.a0967b4.kyma.ondemand.com/<agent-name>/api/... → http://<agent-name>.s4pc.svc.cluster.local:<port>/api/...
```

`<agent-name>` is the Kubernetes Service name, the approuter destination name, the URL path segment, the `AGENT_NAME` in audit rows and logs, and the top-level folder in the Object Store bucket. **One name everywhere.**

### 5.2 Approuter configuration (ConfigMap `agent-approuter-config`)

| Key | Content | Per new agent |
|-----|---------|---------------|
| `xs-app.json` | `routes[]`, one route per agent: `^/<agent>/(.*)$` → `$1`, `authenticationType: xsuaa`, `scope`, `csrfProtection` | + 1 route |
| `destinations` | One destination per agent: `url`, `timeout`, `forwardAuthToken: true` | + 1 destination |
| `httpHeaders` | `Content-Security-Policy: frame-ancestors 'self' https://*.cloud.sap https://*.hana.ondemand.com https://*.build.cloud.sap` | none |

Env on the Deployment: `SEND_XFRAMEOPTIONS=false`, `COOKIES={"SameSite":"None"}` (needed for the Work Zone iframe), `SERVICE_BINDING_ROOT=/bindings`.

> Lessons from deploying approuter 23.5: `httpHeaders` is an **environment variable**, not an `xs-app.json` property, and `COOKIES` must **not** contain `Secure` (the approuter sets it itself on HTTPS). Either mistake makes the approuter crash at startup.

### 5.3 Scaling the approuter

* One replica is enough for interactive use by tens of users. Sessions are held in memory.
* For high availability (2+ replicas), enable the approuter's **external session store** (Redis) **or** sticky sessions on the Istio side. Without one of these, users get logged out when requests switch replicas.
* After a ConfigMap change, run `kubectl -n s4pc rollout restart deploy/agent-approuter`.

---

## 6. Agent runtime contract (Python and Node.js)

Every agent, in any language, must meet this contract. Platform tooling (build script, manifests, approuter, Work Zone) depends only on it.

| # | Contract item | Requirement |
|---|---------------|-------------|
| C1 | **Port** | Listen on `0.0.0.0:$PORT` (default 8000 for Python, 5000 for Node.js). |
| C2 | **Health** | `GET /healthz` → `200 {"ok":true}`. Used by readiness and liveness probes. |
| C3 | **Relative URLs** | The UI must use relative URLs (`api/...`, Vite `base: './'`, CRA `homepage: "."`). The app is served under `/<agent>/`. |
| C4 | **Identity** | Read the user from the `Authorization: Bearer` JWT and validate it with xssec. Never trust a user name sent by the browser. |
| C5 | **LLM access** | Call Claude **directly on SAP AI Core** with the shared `aicore-key` (mounted read-only at `/etc/aicore/key.json`), through the agent-kit LLM client. No other LLM endpoint is allowed. |
| C6 | **Knowledge** | Use Brain via MCP (`BRAIN_MCP_URL=http://brain.s4pc.svc.cluster.local:3002/mcp`). |
| C7 | **Audit** | Exactly **one** `AGENT_AUDIT_LOG` row per user-triggered run (success or failure), plus one `AGENT_AUDIT_USAGE` row per model used, §7.2. |
| C8 | **Logs** | Structured JSON to stdout (SAP logging fields), shipped to Cloud Logging. Business logs **also** go to `AGENT_LOG` in HDI (§7.3, §7.5). |
| C9 | **Non-root** | Run as UID 1000, read-only secrets, no privilege escalation. |
| C10 | **State** | Stateless. Documents go to Object Store, data to HDI. Temporary files only in an `emptyDir` at `/tmp`. No PVC for new agents. |
| C11 | **Labels** | Pod label `app: <agent-name>` **and** `platform.s4pc/agent: "true"`. Network policies select on the second label (§8). |
| C12 | **Malware scan on upload** | Every uploaded file goes to quarantine and is scanned with `scan_file()` / `scanFile()` (agent-kit) **before** it is stored, parsed, indexed or sent to an LLM. Only `CLEAN` files are accepted (§8A). |
| C13 | **Files and last runs** | Store every accepted input and every generated output in Object Store through the agent-kit, which also writes the `AGENT_RUN_FILE` row. Offer a **"Last runs"** view in the UI (`GET /api/runs`) with a download per file (§8B). |

### 6.1 Standard environment (injected by the manifest template)

| Variable / mount | Value | Source |
|------------------|-------|--------|
| `AGENT_NAME` | `<agent-name>` | literal |
| `PORT` | `8000` / `5000` | literal |
| `AICORE_KEY_FILE` | `/etc/aicore/key.json` | secret `aicore-key` (read-only volume) |
| `AICORE_RESOURCE_GROUP` | `growactivaite` | literal |
| `BRAIN_MCP_URL` | `http://brain.s4pc.svc.cluster.local:3002/mcp` | literal |
| `SERVICE_BINDING_ROOT` | `/bindings` | literal |
| `/bindings/xsuaa/*` | XSUAA credentials (for JWT validation) | secret `agent-platform-xsuaa` |
| `/bindings/hdi/*` | HDI credentials | secret `agent-platform-hdi` |
| `/bindings/objectstore/*` | Object Store credentials (`bucket`, `region`, `host`, `access_key_id`, `secret_access_key`) | secret `agent-platform-objectstore` |
| `/bindings/malware/*` | Malware Scanning credentials (`uri`, `certificate`, `key`) | secret `agent-platform-malware` |

The Cloud Logging secret is **not** mounted in agents. Only the Telemetry `LogPipeline` reads it.

### 6.2 Shared client library ("agent-kit")

To keep 50 agents consistent, the platform publishes a thin library for each language, with the same API:

| Function | Python (`agent_kit`) | Node.js (`@s4pc/agent-kit`) |
|----------|----------------------|-----------------------------|
| Current user from request | `get_user(request)` (sap-xssec) | `getUser(req)` (@sap/xssec) |
| AI Core LLM client: OAuth token cache from `aicore-key`, Claude deployment lookup, invoke, usage per call | `llm.messages(...)` | `llm.messages(...)` |
| Start / finish a run, write audit and per-model usage | `with audit.run(user, ...) as r:` | `await audit.run(user, async r => ...)` |
| Agent log to HDI + stdout | `log.info(msg, **ctx)` | `log.info(msg, ctx)` |
| Brain search | `brain.search(query)` | `brain.search(query)` |
| Malware scan of an upload (mTLS, retry on 429, shared limit) | `scan_file(path) -> ScanResult` | `await scanFile(stream)` |
| Store, list and download files | `files.put(run, path, kind)`, `files.list_runs(user)`, `files.open(file_id, user)` | `files.put(...)`, `files.listRuns(user)`, `files.open(fileId, user)` |
| HDI connection pool | `hdbcli` | `@sap/hana-client` |
| S3 client | `boto3` | `@aws-sdk/client-s3` |

The AI Core client can be built on plain HTTPS, as the User Story Agent does today (`agent/llm.py`), or on the SAP Cloud SDK for AI. Either way it uses only `aicore-key`.

---

## 7. Data and observability

### 7.1 One HDI container: `agent-platform-hdi`

* BTP `ServiceInstance` with offering `hana` and plan `hdi-shared`, on the existing SAP HANA Cloud instance, plus **one** `ServiceBinding` (secret `agent-platform-hdi`) that every agent mounts.
* Database artifacts (`.hdbtable`, `.hdbview`, `.hdbindex`) live in a platform repo, `db/src/`, and are deployed by a Kubernetes **Job** that runs `@sap/hdi-deploy` with the same binding.
* Agents connect with the binding's runtime user (DML only). Only the deploy Job uses the design-time user.
* **Pre-requisite:** the HANA Cloud instance must allow connections from the Kyma cluster's egress IPs (HANA Cloud Central → *Allowed connections*).

```mermaid
erDiagram
  AGENT_AUDIT_LOG {
    NVARCHAR_36  ID PK "UUID = run id"
    UTCTIMESTAMP EVENT_TS "Timestamp"
    NVARCHAR_256 USER_ID "User (email or user_name)"
    NVARCHAR_64  AGENT_NAME "Agent Name"
    NVARCHAR_128 LLM_MODEL "LLM Model"
    INTEGER      TOKEN_CONSUMPTION "Token Consumption = in + out"
    NVARCHAR_200 MESSAGE "Message (200 chars)"
    INTEGER      INPUT_TOKENS "recommended"
    INTEGER      OUTPUT_TOKENS "recommended"
    INTEGER      LLM_CALLS "recommended"
    NVARCHAR_16  STATUS "recommended: RUNNING/SUCCESS/ERROR/INTERRUPTED"
    NVARCHAR_16  LEVEL "recommended: INFO/WARN/ERROR"
    NVARCHAR_64  CORRELATION_ID "recommended"
    INTEGER      DURATION_MS "recommended"
  }
  AGENT_AUDIT_USAGE {
    NVARCHAR_36  RUN_ID PK "FK AGENT_AUDIT_LOG.ID"
    NVARCHAR_128 LLM_MODEL PK
    INTEGER      INPUT_TOKENS
    INTEGER      OUTPUT_TOKENS
    INTEGER      LLM_CALLS
  }
  AGENT_LOG {
    NVARCHAR_36   ID PK
    UTCTIMESTAMP  EVENT_TS
    NVARCHAR_64   AGENT_NAME
    NVARCHAR_64   CORRELATION_ID
    NVARCHAR_16   LEVEL
    NVARCHAR_128  LOGGER
    NVARCHAR_256  USER_ID
    NVARCHAR_5000 MESSAGE
    NCLOB         DETAILS "JSON"
  }
  AGENT_RUN_FILE {
    NVARCHAR_36   ID PK "file id"
    NVARCHAR_36   RUN_ID "FK AGENT_AUDIT_LOG.ID"
    NVARCHAR_64   AGENT_NAME
    NVARCHAR_256  USER_ID
    NVARCHAR_8    KIND "INPUT / OUTPUT"
    NVARCHAR_256  FILE_NAME
    NVARCHAR_512  OBJECT_KEY "key in bucket"
    BIGINT        SIZE_BYTES
    NVARCHAR_128  MIME_TYPE
    NVARCHAR_64   SHA256
    NVARCHAR_16   SCAN_STATUS "CLEAN"
    UTCTIMESTAMP  CREATED_TS
    UTCTIMESTAMP  EXPIRES_TS
  }
  AGENT_REGISTRY {
    NVARCHAR_64  AGENT_NAME PK
    NVARCHAR_256 DISPLAY_NAME
    NVARCHAR_16  RUNTIME "python / nodejs"
    NVARCHAR_128 OWNER_TEAM
    NVARCHAR_256 WORKZONE_TILE
    BOOLEAN      ACTIVE
  }
  AGENT_REGISTRY ||--o{ AGENT_AUDIT_LOG : "AGENT_NAME"
  AGENT_REGISTRY ||--o{ AGENT_LOG : "AGENT_NAME"
  AGENT_AUDIT_LOG ||--o{ AGENT_AUDIT_USAGE : "ID = RUN_ID"
  AGENT_AUDIT_LOG ||--o{ AGENT_LOG : "CORRELATION_ID"
  AGENT_AUDIT_LOG ||--o{ AGENT_RUN_FILE : "ID = RUN_ID"
```

### 7.2 Central audit table: `AGENT_AUDIT_LOG`

The required columns, as requested, are mapped to HANA-safe names (`USER` and `TIMESTAMP` are reserved words in SAP HANA):

| Requested column | DB column | Type | Filled from |
|------------------|-----------|------|-------------|
| User | `USER_ID` | `NVARCHAR(256)` | Validated JWT: `email`, falling back to `user_name` |
| Agent Name | `AGENT_NAME` | `NVARCHAR(64)` | `AGENT_NAME` env |
| LLM Model | `LLM_MODEL` | `NVARCHAR(128)` | Model actually used, as returned by AI Core (e.g. `anthropic--claude-4.8-opus`). Comma-separated if a run used several; the exact split is in `AGENT_AUDIT_USAGE`. |
| Token Consumption | `TOKEN_CONSUMPTION` | `INTEGER` | Sum over all LLM calls of the run: input (incl. cache read/creation) + output tokens, from the `usage` of each AI Core response |
| Timestamp | `EVENT_TS` | `UTCTIMESTAMP` | Run start, UTC |
| Message (200 chars) | `MESSAGE` | `NVARCHAR(200)` | Short outcome text, truncated to 200: e.g. `Generated 42 stories for 6 scope items (DE, US)` or `ERROR: AI Core 429 rate limit` |

```sql
-- db/src/AGENT_AUDIT_LOG.hdbtable
COLUMN TABLE "AGENT_AUDIT_LOG" (
  "ID"                NVARCHAR(36)  NOT NULL,
  "EVENT_TS"          UTCTIMESTAMP  NOT NULL,
  "USER_ID"           NVARCHAR(256) NOT NULL,
  "AGENT_NAME"        NVARCHAR(64)  NOT NULL,
  "LLM_MODEL"         NVARCHAR(128),
  "TOKEN_CONSUMPTION" INTEGER       DEFAULT 0,
  "MESSAGE"           NVARCHAR(200),
  "INPUT_TOKENS"      INTEGER       DEFAULT 0,
  "OUTPUT_TOKENS"     INTEGER       DEFAULT 0,
  "LLM_CALLS"         INTEGER       DEFAULT 0,
  "STATUS"            NVARCHAR(16),
  "LEVEL"             NVARCHAR(16)  DEFAULT 'INFO',
  "CORRELATION_ID"    NVARCHAR(64),
  "DURATION_MS"       INTEGER,
  PRIMARY KEY ("ID")
)
```

```sql
-- db/src/AGENT_AUDIT_USAGE.hdbtable  (one row per run and model)
COLUMN TABLE "AGENT_AUDIT_USAGE" (
  "RUN_ID"        NVARCHAR(36)  NOT NULL,
  "LLM_MODEL"     NVARCHAR(128) NOT NULL,
  "INPUT_TOKENS"  INTEGER       DEFAULT 0,
  "OUTPUT_TOKENS" INTEGER       DEFAULT 0,
  "LLM_CALLS"     INTEGER       DEFAULT 0,
  PRIMARY KEY ("RUN_ID", "LLM_MODEL")
)
```

```sql
-- db/src/AGENT_AUDIT_LOG_IDX.hdbindex
INDEX "AGENT_AUDIT_LOG_AGENT_TS" ON "AGENT_AUDIT_LOG" ("AGENT_NAME", "EVENT_TS")
```

**Write rules**
1. **Insert once at run start** (`STATUS='RUNNING'`) and **update at the end**, so a crashed pod leaves a visible row. At startup, an agent marks its own stale `RUNNING` rows as `INTERRUPTED`.
2. Write the `AGENT_AUDIT_USAGE` rows in the same transaction as the final update.
3. Audit writes must **never fail a run**. Catch errors, log them to stdout, and retry once.
4. The tables are **append-only for agents**: grant `INSERT, UPDATE` on own rows via the agent-kit and `SELECT` via views. No `DELETE`.
5. Retention: keep at least 13 months (or your audit policy). A scheduled Job archives or deletes older rows.

**Standard views** (HDI `.hdbview`): `V_AUDIT_BY_AGENT_DAY` (runs, users and tokens per agent per day), `V_AUDIT_BY_USER_MONTH`, `V_TOKENS_BY_MODEL_MONTH`, `V_LAST_RUNS` (runs with their files, for the "Last runs" view). These feed the Platform Admin UI or a SAP Analytics Cloud story.

### 7.3 Agent-specific logs: `AGENT_LOG`

* **One table with an `AGENT_NAME` column**, not 50 tables. Agents only see their own rows through the agent-kit (filtered by `AGENT_NAME`). Platform admins see everything.
* Holds the **business** log lines of a run: steps, decisions, warnings and errors that agent teams and support need to see per run.
* Optional per-agent view, `V_LOG_<AGENT>`, for teams that query with SQL.
* Linked to the audit row by `CORRELATION_ID`, so you can drill down from one run to all of its log lines. The same `CORRELATION_ID` is in Cloud Logging, so you can also jump to the technical logs of the run.
* Retention is shorter (e.g. 90 days). Use HANA range partitioning on `EVENT_TS` if the volume grows.

### 7.4 Token consumption and cost: calculated from the audit tables

There is one source for LLM consumption: **`AGENT_AUDIT_LOG` and `AGENT_AUDIT_USAGE` in HDI**. Nothing else meters tokens.

| Question | Calculated from |
|----------|-----------------|
| Total tokens per agent, per day or month | `SUM(TOKEN_CONSUMPTION)` from `AGENT_AUDIT_LOG`, grouped by `AGENT_NAME` and period |
| Tokens per user | the same, grouped by `USER_ID` |
| Tokens per model (needed for cost, because prices differ per model) | `AGENT_AUDIT_USAGE`, grouped by `LLM_MODEL` |
| Cost | tokens per model × the SAP AI Core (Generative AI Hub) rate for that model, kept in a small rate table or in the report |

```sql
-- db/src/V_TOKENS_BY_MODEL_MONTH.hdbview
VIEW "V_TOKENS_BY_MODEL_MONTH" AS
SELECT a."AGENT_NAME",
       u."LLM_MODEL",
       TO_VARCHAR(a."EVENT_TS", 'YYYY-MM') AS "MONTH",
       COUNT(DISTINCT a."ID")              AS "RUNS",
       COUNT(DISTINCT a."USER_ID")         AS "USERS",
       SUM(u."INPUT_TOKENS")               AS "INPUT_TOKENS",
       SUM(u."OUTPUT_TOKENS")              AS "OUTPUT_TOKENS",
       SUM(u."INPUT_TOKENS" + u."OUTPUT_TOKENS") AS "TOTAL_TOKENS"
FROM "AGENT_AUDIT_LOG" a
JOIN "AGENT_AUDIT_USAGE" u ON u."RUN_ID" = a."ID"
GROUP BY a."AGENT_NAME", u."LLM_MODEL", TO_VARCHAR(a."EVENT_TS", 'YYYY-MM')
```

This only works if every LLM call goes through the agent-kit client (C5) and every run writes its audit rows (C7). The onboarding smoke test checks both (§10.3).

### 7.5 Technical logs: SAP Cloud Logging

Cloud Logging is **in addition to** `AGENT_LOG`, not instead of it.

```mermaid
flowchart LR
  subgraph POD["Agent pod"]
    K["agent-kit log.info()"]
  end
  K -->|"JSON line to stdout<br/>(every log)"| TEL["Kyma Telemetry<br/>LogPipeline<br/>(namespace s4pc)"]
  K -->|"business logs only<br/>INSERT"| HDI[("HDI: AGENT_LOG")]
  TEL -->|"OTLP over mTLS<br/>(agent-platform-cloud-logging)"| CL["SAP Cloud Logging<br/>OpenSearch Dashboards"]
  HDI ---|"same CORRELATION_ID"| CL
```

| | `AGENT_LOG` (HDI) | SAP Cloud Logging |
|---|---|---|
| What | Business log lines of a run | Every stdout line of every pod in `s4pc`: agent logs, stack traces, approuter, brain, start-up errors |
| Who writes | The agent, through `log.*()` in agent-kit | Kyma Telemetry module, automatically. The agent only writes to stdout. |
| Used for | Per-run history in the agent and the admin UI, SQL reporting, joining with audit rows | Search across all agents, dashboards, alerts, troubleshooting a crashed pod |
| Retention | e.g. 90 days | set on the Cloud Logging instance (to confirm, O6) |

**Log format:** agents log **structured JSON to stdout**, using the SAP logging field names: `written_at`, `level`, `msg`, `component_name` (= agent name), `correlation_id`, `remote_user`, `logger`. Libraries: `cf-nodejs-logging-support` (Node.js) and `sap-cf-logging` / `structlog` with the same fields (Python).

**Setup (once, by the platform team):**
1. Create a `ServiceInstance` with offering `cloud-logging` (plan to confirm: `dev`, `standard` or `large`), with OTLP ingest enabled, and one `ServiceBinding` with the secret name `agent-platform-cloud-logging` in `s4pc`.
2. Create one Telemetry `LogPipeline` that reads the `s4pc` namespace and sends to the Cloud Logging OTLP endpoint, with the certificate and key from that secret.
3. Optional: a `TracePipeline` and `MetricPipeline` to the same instance, so Istio traces and pod metrics appear next to the logs.
4. Share the OpenSearch Dashboards URL from the binding with agent teams. Users log in through the dashboards' own login.

```yaml
# k8s/logging/logpipeline.yaml
# Sketch: check the field names with `kubectl explain logpipeline.spec`.
# LogPipeline is cluster-scoped and the cluster is shared, so use a clear name.
apiVersion: telemetry.kyma-project.io/v1alpha1
kind: LogPipeline
metadata:
  name: agent-platform-cloud-logging
spec:
  input:
    application:
      namespaces:
        include: [s4pc]
  output:
    otlp:
      endpoint:
        valueFrom:
          secretKeyRef:
            name: agent-platform-cloud-logging
            namespace: s4pc
            key: ingest-otlp-endpoint
      tls:
        cert:
          valueFrom:
            secretKeyRef:
              name: agent-platform-cloud-logging
              namespace: s4pc
              key: ingest-otlp-cert
        key:
          valueFrom:
            secretKeyRef:
              name: agent-platform-cloud-logging
              namespace: s4pc
              key: ingest-otlp-key
```

**Rule of thumb:** a business fact about a run goes to HDI (audit + `AGENT_LOG`). Every log line also goes to stdout and so to Cloud Logging. Never log secrets, tokens or document content.

---

## 8. Network and security

```mermaid
flowchart LR
  ING["istio-ingressgateway<br/>(istio-system)"] -->|":5000 only"| AR["agent-approuter"]
  AR -->|"pods with label<br/>platform.s4pc/agent=true"| AG["any agent"]
  AG --> BR["brain :3002"]
  AG -->|"egress 443<br/>(OAuth, aicore-key)"| AIC["SAP AI Core"]
  AG -->|"egress 443/30015"| HANA[("HANA Cloud")]
  AG -->|"egress 443 (S3 API)"| OS[("Object Store")]
  AG -->|"egress 443 (mTLS)"| MWS["Malware Scanning"]
  TEL["Telemetry<br/>(kyma-system)"] -->|"egress 443 (mTLS)"| CL["Cloud Logging"]
  X(("anything else")) -.->|"blocked: default-deny-ingress"| AG
```

| Policy | Selects | Allows from | Status |
|--------|---------|-------------|--------|
| `default-deny-ingress` | all pods | nothing | exists |
| `agent-approuter-ingress` | `app=agent-approuter` | istio-ingressgateway, port 5000 | exists |
| `agents-from-approuter` | `platform.s4pc/agent=true` | `app=agent-approuter` | **to create**: one policy for all 50 agents. Replaces per-agent policies like `user-story-agent-ingress`. |
| `brain-ingress` | `app=brain` | `platform.s4pc/agent=true` | **to extend** with the agent label |

Outbound traffic (AI Core, HANA Cloud, Object Store, Malware Scanning) is not restricted today. If an egress policy is added later, it must allow these four on port 443 (and 30015 for HANA if used).

**Secrets: one of each, shared**

| Secret | Created by | Mounted by | Rotation |
|--------|------------|------------|----------|
| `agent-platform-xsuaa` | ServiceBinding (BTP operator) | approuter, all agents (read-only, `/bindings/xsuaa`) | `credRotationPolicy` on the binding |
| `aicore-key` | existing | all agents (`/etc/aicore/key.json`), brain | new AI Core service key, then update the secret and restart the agents |
| `agent-platform-hdi` | ServiceBinding (BTP operator) | all agents (`/bindings/hdi`), HDI deploy Job | `credRotationPolicy` |
| `agent-platform-objectstore` | ServiceBinding (BTP operator) | all agents (`/bindings/objectstore`), file cleanup Job | `credRotationPolicy` |
| `agent-platform-cloud-logging` | ServiceBinding (BTP operator) | **Telemetry LogPipeline only** (not mounted in agents) | `credRotationPolicy`; the pipeline picks up the new secret |
| `agent-platform-malware` | ServiceBinding (BTP operator), X.509 credentials | all agents that accept uploads (`/bindings/malware`) | **The certificate expires yearly.** Rotate the binding before expiry. agent-kit warns 30 days ahead. |
| `dockerregistry-config` | Docker Registry module | all Deployments (`imagePullSecrets`), kaniko build | module-managed |

Additional controls: `runAsNonRoot`, `seccompProfile: RuntimeDefault`, read-only secret mounts (mode 0440), and a `ResourceQuota` and `LimitRange` on the namespace so one agent cannot starve the others.

---

## 8A. Attachment security: SAP Malware Scanning service

Agents take user uploads (Word, PDF, Excel, PowerPoint, CSV and more) and store them, parse them, or pass their text to an LLM. **Each upload must be scanned for malware before any of that happens.** The platform uses **one** SAP Malware Scanning service instance, shared by all agents through one binding, the same as XSUAA, AI Core and HDI.

### 8A.1 Upload flow

```mermaid
flowchart TB
  U["User uploads file"] --> AR["agent-approuter"]
  AR --> AG["Agent<br/>POST /api/files/..."]
  AG --> Q[("Quarantine<br/>/tmp/quarantine (emptyDir)<br/>not readable by agent logic")]
  Q --> SC["agent-kit scan_file()<br/>size + type pre-check"]
  SC -->|"POST /scan<br/>raw bytes, mTLS"| MWS["SAP Malware<br/>Scanning service"]
  MWS -->|"malwareDetected=false<br/>encryptedContentDetected=false"| OK["CLEAN<br/>store in Object Store<br/>+ AGENT_RUN_FILE row<br/>→ parse / LLM / Brain"]
  MWS -->|"malwareDetected=true"| BAD["INFECTED<br/>delete file, 422 to user"]
  MWS -->|"encryptedContentDetected=true"| ENC["UNSCANNABLE<br/>reject (default policy)"]
  MWS -->|"error / 429 after retries"| ERR["SCAN_FAILED<br/>reject: fail closed"]
  BAD & ENC & ERR --> LOG[("AGENT_LOG +<br/>AGENT_AUDIT_LOG<br/>LEVEL=WARN/ERROR")]
  OK --> LOG
```

### 8A.2 Service usage

The details below are taken from SAP's own integration code: the CAP Attachments plugin, `cap-js/attachments`, `srv/malware-scanner/malwareScanner.js`.

| Item | Value |
|------|-------|
| Service | SAP Malware Scanning service (BTP). One `ServiceInstance` + one `ServiceBinding` named `agent-platform-malware`. |
| Offering / plan name | **To confirm** in the BTP cockpit Service Marketplace for the subaccount (commonly `malware-scanner` / `clamav`). Not verified for this document. |
| Scan call | `POST https://<uri>/scan`, body = **raw file bytes** (streamed, not multipart), synchronous response |
| Authentication | **mTLS**: client `certificate` + `key` from the binding. The certificate is valid for 1 year and must be renewed. Basic auth (`username`/`password`) is **deprecated**, so don't use it. |
| Response fields | `malwareDetected` (bool), `encryptedContentDetected` (bool: parts could not be scanned), `scanSize` (bytes), `finding` (signature name), `mimeType` (detected type), `SHA256` |
| Success / errors | HTTP 2xx = scanned. Anything else = scan failed. **HTTP 429** = rate limit: retry and honour `Retry-After`. |
| Rate limit | **30 concurrent scan requests per subaccount** (SAP CAP plugin README). **All 50 agents share this limit.** |
| Max file size / timeout | **To confirm** in the service documentation. Agents also enforce their own upload limit (proposal: 50 MB per file) before scanning. |

### 8A.3 Platform rules (enforced by agent-kit)

| # | Rule |
|---|------|
| M1 | **Scan before use.** Uploads land in an in-pod quarantine folder. Only files with status `CLEAN` are written to Object Store, and agent logic reads uploaded files only from there. |
| M2 | **Fail closed.** If the scan fails (error, timeout, or 429 after retries), the upload is rejected. It is never accepted unscanned. |
| M3 | **Encrypted or password-protected content is rejected by default** (`encryptedContentDetected=true`), because it could not be scanned. A per-agent exception needs security approval (D5). |
| M4 | **Check type and size before scanning.** Agents allow-list file extensions and MIME types, and compare `mimeType` from the scan with the extension. A mismatch is rejected. |
| M5 | **Share the 30-concurrent limit.** agent-kit allows at most **3 concurrent scans per pod** and retries 429 with backoff (5 attempts, 1 s → 30 s, honouring `Retry-After`), so 50 agents stay under the subaccount limit. If upload volume grows, add a central `scan-proxy` Deployment with one global queue. |
| M6 | **Record every result.** Write an `AGENT_LOG` row per file (status, `finding`, `SHA256`, `scanSize`). A rejected upload also writes an `AGENT_AUDIT_LOG` row with `LEVEL=WARN` and `MESSAGE` like `Upload rejected: malware detected (Win.Test.EICAR) in KDD.xlsx`. |
| M7 | **Keep the hash.** Store `SHA256` in `AGENT_RUN_FILE`, so the same file can be recognised later and incidents can be traced. |
| M8 | **Rescan stored files.** Stored files older than 3 days are rescanned before they are reused as input (the same default as SAP's CAP plugin). Downloads of a user's own previous files do not need a rescan. |
| M9 | **Test with EICAR.** The onboarding smoke test (§10.3) uploads the EICAR test file and expects a rejection. |

---

## 8B. Documents and run history: SAP BTP Object Store

All documents of all agents are stored in **one** SAP BTP Object Store instance (one S3 bucket on AWS, in the same region as the cluster, eu-central-1), shared through one binding. Pods keep no files, so agents can restart, scale or move without losing anything. Every agent shows the user a **"Last runs"** list with the files of each run to download.

### 8B.1 Store and download flow

```mermaid
flowchart TB
  subgraph AG["Agent (any)"]
    UP["Upload<br/>POST /api/files/..."]
    GEN["Run<br/>POST /api/generate"]
    LR["Last runs<br/>GET /api/runs"]
    DL["Download<br/>GET /api/runs/{run}/files/{file}"]
  end
  UP -->|"after CLEAN scan (§8A)"| KIT["agent-kit files.put()"]
  GEN -->|"generated output"| KIT
  KIT -->|"PUT object"| OS[("Object Store bucket<br/>{agent}/{yyyy}/{mm}/{run}/input|output/…")]
  KIT -->|"INSERT"| IDX[("HDI: AGENT_RUN_FILE")]
  LR -->|"runs + files of this user and agent"| IDX
  DL -->|"1 check owner (USER_ID, AGENT_NAME)"| IDX
  DL -->|"2 GET object, stream to user"| OS
```

### 8B.2 Service usage

| Item | Value |
|------|-------|
| Service | SAP BTP Object Store. One `ServiceInstance` (offering `objectstore`, plan `s3-standard` on AWS; **to confirm** in the subaccount's Service Marketplace) + one `ServiceBinding` named `agent-platform-objectstore`. |
| Bucket | The service creates **one bucket** per instance. Its name is in the binding (`bucket`). Not public. Encrypted at rest by the provider. |
| Credentials | `access_key_id`, `secret_access_key`, `bucket`, `region`, `host`, from the binding, mounted at `/bindings/objectstore`. |
| Client | Standard S3 SDK: `boto3` (Python), `@aws-sdk/client-s3` (Node.js), wrapped by agent-kit `files.*`. |
| Object key | `<agent-name>/<yyyy>/<mm>/<run-id>/input/<file-id>-<file-name>` (and `/output/` for generated files). The agent name keeps agents apart. No user name or email in the key; ownership is in `AGENT_RUN_FILE`. |
| Index | Every object has one `AGENT_RUN_FILE` row in HDI (run, user, agent, kind, name, size, MIME type, SHA256, expiry). The "Last runs" view reads only HDI, never lists the bucket. |

```python
# agent-kit sketch (Python)
import boto3, json, pathlib
b = {f.name: f.read_text() for f in pathlib.Path("/bindings/objectstore").iterdir() if f.is_file()}
s3 = boto3.client("s3", region_name=b["region"],
                  aws_access_key_id=b["access_key_id"], aws_secret_access_key=b["secret_access_key"])
key = f"{agent}/{run_ts:%Y/%m}/{run_id}/output/{file_id}-{name}"
s3.upload_file(local_path, b["bucket"], key)                 # store
body = s3.get_object(Bucket=b["bucket"], Key=key)["Body"]   # download → stream to the user
```

### 8B.3 "Last runs" in every agent

* `GET /api/runs` returns the user's last runs **for this agent** (default 20): time, status, message, model, tokens and the files of each run (inputs and outputs). It reads the view `V_LAST_RUNS`, filtered by `AGENT_NAME` and the validated `USER_ID`.
* `GET /api/runs/{run}/files/{file}` checks in HDI that the file belongs to this user and this agent, then streams it from Object Store with the original file name.
* Users with the `Admin` scope can see and download the runs of all users of the agent.
* Files whose `EXPIRES_TS` has passed are shown as *expired* (the audit row stays, the file is gone).
* The User Story Agent's existing audit table and download links are the first version of this view. They move to the agent-kit with HDI and Object Store.

### 8B.4 Platform rules (enforced by agent-kit)

| # | Rule |
|---|------|
| F1 | **Only clean files are stored.** Uploads reach Object Store only after a `CLEAN` scan (§8A). |
| F2 | **Every object has an index row.** `files.put()` writes the object and the `AGENT_RUN_FILE` row together. If the row cannot be written, the object is deleted again. |
| F3 | **Downloads go through the agent.** The browser never gets bucket credentials. Files are streamed by the agent after the owner check, so XSUAA protects every download. Short-lived pre-signed URLs (≤ 5 minutes) are allowed only for very large files, after the same check. |
| F4 | **Agents stay in their own folder.** agent-kit only reads and writes keys that start with `AGENT_NAME/`. |
| F5 | **Retention.** Files expire after a set period (proposal: 90 days, O7). A daily cleanup Job deletes expired objects and marks their rows. Audit rows are kept longer (13 months). |
| F6 | **Size limit.** The same per-file limit as for scanning (proposal: 50 MB), and a per-run limit for generated outputs. |
| F7 | **No secrets or credentials in documents' metadata or keys.** |

---

## 9. SAP Build Work Zone (1 site, 50 tiles)

```mermaid
flowchart LR
  subgraph WZ["Build Work Zone site: AI Agents"]
    direction TB
    G1["Group: Delivery Agents"] --- T1["Tile: User Story Agent"] & T2["Tile: …"]
    G2["Group: Build Agents"] --- T3["Tile: RICEFW Builder"] & T4["Tile: …"]
  end
  T1 & T2 & T3 & T4 -->|"URL https://agents.a0967b4…/{agent}/"| AR["agent-approuter<br/>(one session for all tiles)"]
```

* **One URL app per agent** in the Content Manager: URL `https://agents.a0967b4.kyma.ondemand.com/<agent>/`, open in place (embedded). Assign it to a catalog, a group (by business area) and a Work Zone role.
* Visibility: map the Work Zone role to the matching **role collection** (e.g. `Agent Platform User`, or `Agent – <Name>` for restricted agents), so users only see tiles they can open.
* **One login:** all tiles share the approuter session (same host), so users sign in once.
* Embedding needs (already configured): the CSP `frame-ancestors` for the Work Zone domains, `SEND_XFRAMEOPTIONS=false`, and `COOKIES={"SameSite":"None"}`.
* Downloads from "Last runs" work inside the Work Zone iframe, because they come from the same host as the agent.
* Optional: use a Work Zone **content provider** to manage the 50 tiles as code instead of by hand.

---

## 10. Build, deploy and onboarding

### 10.1 Repository layout (per agent)

```
<agent-repo>/
├─ Dockerfile                 # from the Python or Node.js template below
├─ k8s/agent.yaml             # from the template: Deployment, Service
├─ src/ or agent/             # agent code
└─ ui/                        # optional front end (relative URLs!)
```

**Python template** (as used by the User Story Agent):
```dockerfile
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8000
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -u 1000 -m app
USER 1000
EXPOSE 8000
CMD ["python", "-m", "agent.server"]
```

**Node.js template:**
```dockerfile
FROM node:22-slim
ENV NODE_ENV=production PORT=5000
WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev
COPY . .
USER node
EXPOSE 5000
CMD ["node", "server.js"]
```

### 10.2 Build pipeline (no public registry, no Docker on laptops)

```mermaid
flowchart LR
  DEV["Developer<br/>git commit"] --> SCR["k8s/build-image.ps1<br/>-Name {agent}"]
  SCR -->|"git archive → kubectl cp"| KAN["kaniko pod<br/>(temporary, s4pc)"]
  KAN -->|push| REG[("dockerregistry.docker-registry<br/>.svc:5000/{agent}:{tag}")]
  REG -->|"pull localhost:32137/{agent}"| DEP["Deployment {agent}"]
```

* Recommendation for 50 agents: tag images with the **git SHA** (in addition to `latest`) and set that tag in the Deployment, so rollbacks are a one-line change.
* The registry uses filesystem storage inside the cluster. Size it for about 50 images × several versions, and add a cleanup job for old tags.
* Later, this can move to a CI pipeline (GitHub Actions or a Kyma-hosted runner) that runs the same kaniko step inside the cluster.

### 10.3 Onboarding checklist: agent #N

| Step | Who | Action |
|------|-----|--------|
| 1 | Agent team | Meet the runtime contract (§6): `/healthz`, relative URLs, agent-kit for user, LLM, audit, logs, files and "Last runs". |
| 2 | Agent team | Copy `Dockerfile` and `k8s/agent.yaml` from the template. Set `AGENT_NAME`, port and resources. |
| 3 | Agent team | `.\k8s\build-image.ps1 -Name <agent>` then `kubectl apply -f k8s/agent.yaml` |
| 4 | Platform | Add 1 route and 1 destination to `agent-approuter-config`, then `kubectl apply` and `rollout restart deploy/agent-approuter`. |
| 5 | Platform | Insert a row in `AGENT_REGISTRY`. Optional: add a per-agent scope and role collection to `agent-platform-xsuaa`. |
| 6 | Platform | Work Zone: create the URL app and tile, assign it to a group and role. |
| 7 | Both | Smoke test: open the tile and run once. Check the `AGENT_AUDIT_LOG` row with tokens, the `AGENT_AUDIT_USAGE` row, the `AGENT_LOG` rows and the Cloud Logging entries by `CORRELATION_ID`. Check the run appears under "Last runs" and its files download. Upload the **EICAR** test file and confirm it is rejected, logged and **not** stored in Object Store. |

No new secrets, XSUAA instances, APIRules, HDI containers, buckets or Cloud Logging instances are created at any step.

### 10.4 Capacity planning (50 agents)

| Item | Per agent (typical) | 50 agents |
|------|---------------------|-----------|
| CPU request / limit | 250m / 1 | 12.5 vCPU requested |
| Memory request / limit | 512 Mi / 2 Gi | 25 GiB requested |
| Object Store | inputs + outputs per run × runs × retention | sized by usage, billed by the service |
| Cloud Logging | log volume per day × retention | plan chosen by volume (O6) |
| Approuter | — | 1–2 replicas, 0.5 vCPU / 512 Mi each |

Size the Kyma worker pool from these numbers, plus headroom for brain and the kaniko builds. Set a namespace `ResourceQuota` to match.

---

## 11. Current state vs. target (as of 2026-12-23)

| Area | Deployed today | Target | Action |
|------|----------------|--------|--------|
| Approuter + XSUAA | `agent-approuter` + `agent-platform-xsuaa`, scope `User`, embedded in Work Zone ✔ | same, plus optional per-agent scopes | none |
| Agent exposure | `user-story-agent` private, per-agent NetworkPolicy ✔ | label-based policy for all agents | create `agents-from-approuter`, add label |
| LLM access | User Story Agent calls AI Core directly with `aicore-key`, finds the Claude deployments itself, counts tokens per call ✔ | same, in agent-kit for all agents | move `agent/llm.py` logic into agent-kit (Python and Node.js) |
| Audit | User Story Agent writes **SQLite** `audit.db` on its PVC | central `AGENT_AUDIT_LOG` + `AGENT_AUDIT_USAGE` in HDI | create `agent-platform-hdi`, deploy tables, move writes to agent-kit |
| Token consumption reporting | per agent, in its own SQLite table | views on the HDI audit tables (§7.4) | deploy the views |
| Agent logs | stdout only | `AGENT_LOG` in HDI **and** Cloud Logging | via agent-kit |
| Cloud Logging | Telemetry module installed, **no pipeline, no instance** | `agent-platform-cloud-logging` + `LogPipeline` for `s4pc` | create ServiceInstance, binding and LogPipeline |
| Documents | uploads and outputs on the agent's PVC (`/data`) | Object Store + `AGENT_RUN_FILE`, "Last runs" with download | create `agent-platform-objectstore`, move file handling to agent-kit, remove the PVC |
| JWT handling | decoded, not validated | validated with xssec | via agent-kit |
| Images | `:latest` tag | git-SHA tags | update `build-image.ps1` + manifests |
| HDI container | none for agents (`growactive-tools-hdi` belongs to another app) | `agent-platform-hdi` (shared) | create ServiceInstance + binding |
| Malware scanning | **none**: the User Story Agent stores and parses uploads (`POST /api/files/{slot}`) **without scanning** | every upload scanned by `agent-platform-malware` before use (§8A) | create the ServiceInstance + binding; add quarantine + `scan_file()` to the upload endpoint. **High priority.** |

---

## 12. Decisions and open points

| # | Decision / question | Recommendation |
|---|---------------------|----------------|
| D1 | One audit row per run or per LLM call? | **Per run** in `AGENT_AUDIT_LOG`, plus one `AGENT_AUDIT_USAGE` row per model used in the run. |
| D2 | Separate log table per agent? | **No.** One `AGENT_LOG` table with `AGENT_NAME`, plus optional views. |
| D3 | How do agents reach the LLM? | **Directly on SAP AI Core with the shared `aicore-key`**, through the agent-kit client. No other path. |
| D4 | Who can read audit data and files? | `Admin` scope sees all. Users see only their own runs and files (filtered by `USER_ID`). |
| D5 | Accept encrypted or password-protected uploads? | **No** by default (they can't be scanned). Exceptions only per agent, with security approval. |
| D6 | How is consumption calculated? | **Only from the audit tables** (§7.4). Cost = tokens per model × AI Core rate. |
| D7 | Does Cloud Logging replace `AGENT_LOG`? | **No.** Both are kept: `AGENT_LOG` for business logs per run, Cloud Logging for all technical logs. |
| D8 | How are files downloaded? | Streamed through the agent after an owner check. Pre-signed URLs only for very large files. |
| O1 | HANA Cloud instance for `agent-platform-hdi` | Confirm which HANA Cloud instance and its allowed-connections setting. |
| O2 | Audit retention period | Confirm with compliance (proposal: 13 months audit, 90 days logs). |
| O3 | Approuter high availability | Decide whether two replicas plus an external session store are needed. |
| O4 | Agent-kit ownership | Platform team owns and versions it. Agents pin a version. |
| O5 | Malware Scanning service details | Confirm the offering and plan name in the subaccount's Service Marketplace, the maximum file size and timeout, and the commercial model. |
| O6 | Cloud Logging plan and retention | Choose the plan (`dev` / `standard` / `large`) by daily log volume, and set the retention. Confirm the cost. |
| O7 | Object Store plan and file retention | Confirm the plan name in the Service Marketplace, the file retention (proposal: 90 days), whether bucket lifecycle rules are allowed (otherwise the cleanup Job does it), and the cost. |

---

## 13. References

| Topic | Source |
|-------|--------|
| SAP Malware Scanning service, developer guide | https://help.sap.com/docs/malware-scanning-service/sap-malware-scanning-service/developing-applications-with-sap-malware-scanning-service |
| SAP Malware Scanning service, catalog | https://discovery-center.cloud.sap/serviceCatalog/malware-scanning-service |
| Scan call, mTLS, response fields, 30-concurrent limit (SAP reference code) | https://github.com/cap-js/attachments (`srv/malware-scanner/malwareScanner.js`, `README.md`) |
| SAP Cloud Logging | https://help.sap.com/docs/cloud-logging |
| Kyma Telemetry: integrate with SAP Cloud Logging (`LogPipeline`) | https://kyma-project.io (Telemetry module, *Integrate with SAP Cloud Logging*) |
| SAP BTP Object Store | https://help.sap.com/docs/object-store |
| SAP AI Core (Generative AI Hub, inference API) | https://help.sap.com/docs/sap-ai-core |
| SAP Application Router (`xs-app.json`, `httpHeaders`, `COOKIES`) | `@sap/approuter` README (npm) |
| SAP BTP service operator (ServiceInstance / ServiceBinding on Kyma) | https://github.com/SAP/sap-btp-service-operator |
| Kyma APIRule v2, Docker Registry, Telemetry modules | https://kyma-project.io |
