# AI Agent Platform on SAP BTP Kyma: Deployment Architecture

**Scope:** how 50+ AI agents (Python or Node.js) are deployed, secured, exposed and audited on SAP BTP. It covers deployment and runtime only, not how each agent works internally.

**Reference implementation:** the *User Story Agent* in this repo (`k8s/`, `agent/`) is the first agent built this way.

**Cluster:** `a0967b4.kyma.ondemand.com`, namespace **`s4pc`**

---

## 1. Principles

| # | Principle | What it means in practice |
|---|-----------|---------------------------|
| 1 | **One of each shared service** | 1 Kyma namespace, 1 approuter, 1 XSUAA instance, 1 AI Core service key, 1 HDI container, 1 LLM gateway, 1 Brain. 50 agents reuse them. |
| 2 | **Agents carry no secrets of their own** | Every agent mounts the *same* existing secrets read-only. No per-agent XSUAA, AI Core key or DB user. |
| 3 | **Agents are private** | No agent has a public URL. The only public entry is the approuter, and network policies enforce this. |
| 4 | **Login once** | Users sign in once (XSUAA via the approuter), and every Work Zone tile reuses that session. |
| 5 | **Every LLM call is metered, every run is audited** | Token usage is measured centrally (LLM gateway) and written per run to one central audit table in HDI. |
| 6 | **Language-neutral contract** | Python and Node.js agents follow the same small runtime contract (§6), so platform tooling treats them the same way. |
| 7 | **No unscanned file is ever processed** | Every file a user uploads is sent to the **SAP Malware Scanning service** first. Only files that come back clean are parsed, stored or sent to an LLM (§8A). |
| 8 | **Onboarding is configuration, not code** | Adding agent #51 means one image, one manifest from the template, one approuter route and one Work Zone tile. |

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
    CL["SAP Cloud Logging<br/>(optional, technical logs)"]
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

    LLMGW["llm-gateway<br/>Anthropic-compatible API<br/>budgets + usage metering"]
    BRAIN["brain<br/>SAP knowledge base<br/>MCP :3002"]
    REG[("Internal registry<br/>docker-registry")]
    SEC{{"Shared secrets<br/>agent-platform-xsuaa · aicore-key · agent-platform-hdi<br/>agent-platform-malware · llm-gateway-token"}}
  end

  U -->|HTTPS| WZ
  WZ -->|iframe / URL tile| GW
  GW --> AR
  AR <-->|OAuth2 login| XSUAA
  AR -->|"/{agent}/* + user JWT"| AGENTS
  AGENTS -->|LLM calls| LLMGW
  AGENTS -->|knowledge lookup| BRAIN
  AGENTS -->|audit + agent logs| HANA
  AGENTS -->|"scan every upload<br/>(mTLS)"| MWS
  LLMGW -->|invoke| AIC
  BRAIN -->|embeddings| AIC
  AGENTS -.->|stdout| CL
  REG -.->|images| AGENTS
  SEC -.->|mounted read-only by all pods| AGENTS
```

### 2.1 Component catalogue

| Component | Kind | Count | Owner | Purpose |
|-----------|------|-------|-------|---------|
| Build Work Zone site | BTP SaaS | 1 site, 50 tiles | Platform | Single launchpad. Each tile opens `https://agents.a0967b4.kyma.ondemand.com/<agent>/`. |
| `agent-approuter` | Deployment + Service + APIRule | 1 | Platform | XSUAA login, session, path routing to agents, CSP / cookie settings for Work Zone embedding. |
| `agent-platform-xsuaa` | BTP ServiceInstance + ServiceBinding | 1 | Platform | Identity and authorization for all agents (scopes and role collections). |
| `aicore-key` | Secret (AI Core service key) | 1 | Platform | Access to AI Core. Used by `llm-gateway` and `brain`, and by agents that call AI Core directly. |
| `llm-gateway` | Deployment + Service | 1 | Platform | Single path to Claude: model aliasing, daily budgets, per-call usage metering. |
| `brain` | Deployment + Service | 1 | Platform | Shared SAP knowledge (MCP over HTTP), hybrid search with Titan embeddings. |
| `agent-platform-hdi` | BTP ServiceInstance (`hana` / `hdi-shared`) + binding | 1 | Platform | Central audit table and agent-specific log tables. |
| `agent-platform-malware` | BTP ServiceInstance (SAP Malware Scanning service) + binding | 1 | Platform | Scans every uploaded file before an agent reads it (§8A). |
| Agent `<name>` | Deployment + Service + NetworkPolicy (+ optional PVC) | 50 | Agent team | The agent itself (UI + API), Python or Node.js. |
| Internal registry | Kyma Docker Registry module | 1 | Platform | Stores agent images. Built inside the cluster with kaniko (`k8s/build-image.ps1`). |

---

## 3. Request flow (one agent run)

**Why the audit row is written by the agent and not the gateway:** only the agent knows the business event (one *run*, its outcome and a meaningful message). The gateway still meters every call per client for budgets, so token totals can be reconciled between the two (§7.4).

```mermaid
sequenceDiagram
  autonumber
  actor User
  participant WZ as Build Work Zone
  participant AR as agent-approuter
  participant X as XSUAA
  participant AG as Agent (e.g. user-story-agent)
  participant GW as llm-gateway
  participant AI as SAP AI Core
  participant BR as brain (MCP)
  participant DB as HDI container
  participant MS as Malware Scanning

  User->>WZ: open tile "User Story Agent"
  WZ->>AR: GET /user-story-agent/ (iframe)
  AR->>X: no session → OAuth2 authorize
  X-->>AR: auth code → JWT (scopes, user, email)
  AR->>AG: GET / (prefix stripped) + Authorization: Bearer JWT
  AG-->>User: agent UI
  User->>AR: POST /user-story-agent/api/files/kdd (upload)
  AR->>AG: file + JWT
  AG->>MS: POST /scan (raw bytes, mTLS)
  MS-->>AG: malwareDetected, encryptedContentDetected, SHA256
  alt clean
    AG->>AG: store file (quarantine → accepted)
  else malware or unscannable
    AG->>AG: delete file
    AG->>DB: AGENT_LOG + AGENT_AUDIT_LOG "Upload rejected: …"
    AG-->>User: 422 file rejected
  end
  User->>AR: POST /user-story-agent/api/generate
  AR->>AG: POST /api/generate + JWT
  AG->>AG: validate JWT (xssec), read user, start run (correlation id)
  AG->>BR: search SAP knowledge (optional)
  loop each LLM call
    AG->>GW: /v1/messages (model alias, X-Agent-Name, X-Correlation-Id)
    GW->>AI: invoke Claude deployment
    AI-->>GW: completion + usage
    GW-->>AG: completion + usage (input/output tokens)
  end
  AG->>DB: INSERT AGENT_LOG rows (agent-specific, during run)
  AG->>DB: INSERT AGENT_AUDIT_LOG (1 row per run: user, agent, model, tokens, message)
  AG-->>User: result
```

---

## 4. Identity and access (1 XSUAA, 50 agents)

### 4.1 XSUAA design

One instance, `agent-platform-xsuaa` (`xsappname: agent-platform`, plan `application`), declared as a Kyma `ServiceInstance` in `k8s/approuter/approuter.yaml`.

| Artifact | Value | Notes |
|----------|-------|-------|
| Base scope | `$XSAPPNAME.User` | Access to the platform. Today every route requires it. |
| Per-agent scope (optional) | `$XSAPPNAME.<AgentName>` e.g. `$XSAPPNAME.UserStoryAgent` | Add when an agent must be restricted to specific users. |
| Admin scope | `$XSAPPNAME.Admin` | Read access to all audit rows, platform admin UI. |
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

`<agent-name>` is the Kubernetes Service name, the approuter destination name, the URL path segment, and the `AGENT_NAME` in audit rows. **One name everywhere.**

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
| C5 | **LLM access** | Call Claude **through `llm-gateway`** (`ANTHROPIC_BASE_URL=http://llm-gateway:8080`, token from `llm-gateway-token`). Send `X-Agent-Name` and `X-Correlation-Id`. |
| C6 | **Knowledge** | Use Brain via MCP (`BRAIN_MCP_URL=http://brain.s4pc.svc.cluster.local:3002/mcp`). |
| C7 | **Audit** | Exactly **one** `AGENT_AUDIT_LOG` row per user-triggered run (success or failure), §7.2. |
| C8 | **Logs** | Structured JSON to stdout (SAP logging fields, §7.5). Business logs go to `AGENT_LOG` in HDI. |
| C9 | **Non-root** | Run as UID 1000, read-only secrets, no privilege escalation. |
| C10 | **State** | Stateless if possible. If state is needed, use a PVC mounted at `/data` with `replicas: 1` and `strategy: Recreate`. |
| C11 | **Labels** | Pod label `app: <agent-name>` **and** `platform.s4pc/agent: "true"`. Network policies select on the second label (§8). |
| C12 | **Malware scan on upload** | Every uploaded file goes to quarantine and is scanned with `scan_file()` / `scanFile()` (agent-kit) **before** it is parsed, stored, indexed or sent to an LLM. Only `CLEAN` files are accepted (§8A). |

### 6.1 Standard environment (injected by the manifest template)

| Variable | Value | Source |
|----------|-------|--------|
| `AGENT_NAME` | `<agent-name>` | literal |
| `PORT` | `8000` / `5000` | literal |
| `ANTHROPIC_BASE_URL` | `http://llm-gateway:8080` | literal |
| `ANTHROPIC_AUTH_TOKEN` | gateway token | `secretKeyRef: llm-gateway-token/GATEWAY_TOKEN` |
| `BRAIN_MCP_URL` | `http://brain.s4pc.svc.cluster.local:3002/mcp` | literal |
| `SERVICE_BINDING_ROOT` | `/bindings` | literal |
| `/bindings/xsuaa/*` | XSUAA credentials (for JWT validation) | secret `agent-platform-xsuaa` |
| `/bindings/hdi/*` | HDI credentials | secret `agent-platform-hdi` |
| `/bindings/malware/*` | Malware Scanning credentials (`uri`, `certificate`, `key`) | secret `agent-platform-malware` |
| `AICORE_KEY_FILE` (only if calling AI Core directly) | `/etc/aicore/key.json` | secret `aicore-key` |

### 6.2 Shared client library ("agent-kit")

To keep 50 agents consistent, the platform publishes a thin library for each language, with the same API:

| Function | Python (`agent_kit`) | Node.js (`@s4pc/agent-kit`) |
|----------|----------------------|-----------------------------|
| Current user from request | `get_user(request)` (sap-xssec) | `getUser(req)` (@sap/xssec) |
| LLM client (via gateway), usage captured per run | `llm.messages(...)` (anthropic SDK) | `llm.messages(...)` (@anthropic-ai/sdk) |
| Start / finish a run, write audit | `with audit.run(user, ...) as r:` | `await audit.run(user, async r => ...)` |
| Agent log to HDI + stdout | `log.info(msg, **ctx)` | `log.info(msg, ctx)` |
| Brain search | `brain.search(query)` | `brain.search(query)` |
| Malware scan of an upload (mTLS, retry on 429, shared limit) | `scan_file(path) -> ScanResult` | `await scanFile(stream)` |
| HDI connection pool | `hdbcli` | `@sap/hana-client` |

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
    NVARCHAR_36  ID PK "UUID"
    UTCTIMESTAMP EVENT_TS "Timestamp"
    NVARCHAR_256 USER_ID "User (email or user_name)"
    NVARCHAR_64  AGENT_NAME "Agent Name"
    NVARCHAR_128 LLM_MODEL "LLM Model"
    INTEGER      TOKEN_CONSUMPTION "Token Consumption = in + out"
    NVARCHAR_200 MESSAGE "Message (200 chars)"
    INTEGER      INPUT_TOKENS "recommended"
    INTEGER      OUTPUT_TOKENS "recommended"
    INTEGER      LLM_CALLS "recommended"
    NVARCHAR_16  STATUS "recommended: SUCCESS/ERROR/INTERRUPTED"
    NVARCHAR_16  LEVEL "recommended: INFO/WARN/ERROR"
    NVARCHAR_64  CORRELATION_ID "recommended"
    INTEGER      DURATION_MS "recommended"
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
  AGENT_AUDIT_LOG ||--o{ AGENT_LOG : "CORRELATION_ID"
```

### 7.2 Central audit table: `AGENT_AUDIT_LOG`

The required columns, as requested, are mapped to HANA-safe names (`USER` and `TIMESTAMP` are reserved words in SAP HANA):

| Requested column | DB column | Type | Filled from |
|------------------|-----------|------|-------------|
| User | `USER_ID` | `NVARCHAR(256)` | Validated JWT: `email`, falling back to `user_name` |
| Agent Name | `AGENT_NAME` | `NVARCHAR(64)` | `AGENT_NAME` env |
| LLM Model | `LLM_MODEL` | `NVARCHAR(128)` | Model actually used, as returned by the gateway or AI Core (e.g. `anthropic--claude-4.8-opus`). Comma-separated if a run used several. |
| Token Consumption | `TOKEN_CONSUMPTION` | `INTEGER` | Sum over all LLM calls of the run: input (incl. cache read/creation) + output tokens |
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
-- db/src/AGENT_AUDIT_LOG_IDX.hdbindex
INDEX "AGENT_AUDIT_LOG_AGENT_TS" ON "AGENT_AUDIT_LOG" ("AGENT_NAME", "EVENT_TS")
```

**Write rules**
1. **Insert once at run start** (`STATUS='RUNNING'`) and **update at the end**, so a crashed pod leaves a visible row. At startup, an agent marks its own stale `RUNNING` rows as `INTERRUPTED`.
2. Audit writes must **never fail a run**. Catch errors, log them to stdout, and retry once.
3. The table is **append-only for agents**: grant `INSERT, UPDATE` on own rows via the agent-kit and `SELECT` via views. No `DELETE`.
4. Retention: keep at least 13 months (or your audit policy). A scheduled Job archives or deletes older rows.

**Standard views** (HDI `.hdbview`): `V_AUDIT_BY_AGENT_DAY` (runs, users and tokens per agent per day), `V_AUDIT_BY_USER_MONTH`, `V_TOKENS_BY_MODEL`. These feed the Platform Admin UI or a SAP Analytics Cloud story.

### 7.3 Agent-specific logs: `AGENT_LOG`

* **One table with an `AGENT_NAME` column**, not 50 tables. Agents only see their own rows through the agent-kit (filtered by `AGENT_NAME`). Platform admins see everything.
* Optional per-agent view, `V_LOG_<AGENT>`, for teams that query with SQL.
* Linked to the audit row by `CORRELATION_ID`, so you can drill down from one run to all of its log lines.
* Retention is shorter (e.g. 90 days). Use HANA range partitioning on `EVENT_TS` if the volume grows.

### 7.4 Token metering: two layers that reconcile

| Layer | Where | Granularity | Used for |
|-------|-------|-------------|----------|
| `llm-gateway` usage DB | gateway (`USAGE_DB`) | per LLM call, per client token | daily budgets (`DEFAULT_DAILY_BUDGET`), rate protection |
| `AGENT_AUDIT_LOG` | HDI | per run, per user, per agent | audit, chargeback, reporting |

A daily check compares `SUM(TOKEN_CONSUMPTION)` per agent against the gateway usage per client. Differences point to agents that bypass the gateway or skip audit rows.

### 7.5 Technical logs (SAP logging format)

* Agents log **structured JSON to stdout**, using the SAP logging field names: `written_at`, `level`, `msg`, `component_name` (= agent name), `correlation_id`, `remote_user`, `logger`. Libraries: `cf-nodejs-logging-support` (Node.js) and `sap-cf-logging` / `structlog` with the same fields (Python).
* The Kyma **Telemetry** module (`LogPipeline`) ships stdout to **SAP Cloud Logging** for search and dashboards. This is optional, but recommended at 50 agents.
* Rule of thumb: **business facts → HDI**, **technical noise → Cloud Logging**.

---

## 8. Network and security

```mermaid
flowchart LR
  ING["istio-ingressgateway<br/>(istio-system)"] -->|":5000 only"| AR["agent-approuter"]
  AR -->|"pods with label<br/>platform.s4pc/agent=true"| AG["any agent"]
  AG --> GW["llm-gateway :8080"]
  AG --> BR["brain :3002"]
  AG -->|"egress 443/30015"| HANA[("HANA Cloud")]
  AG -->|"egress 443 (mTLS)"| MWS["Malware Scanning"]
  X(("anything else")) -.->|"blocked: default-deny-ingress"| AG
```

| Policy | Selects | Allows from | Status |
|--------|---------|-------------|--------|
| `default-deny-ingress` | all pods | nothing | exists |
| `agent-approuter-ingress` | `app=agent-approuter` | istio-ingressgateway, port 5000 | exists |
| `agents-from-approuter` | `platform.s4pc/agent=true` | `app=agent-approuter` | **to create**: one policy for all 50 agents. Replaces per-agent policies like `user-story-agent-ingress`. |
| `llm-gateway-ingress` | `app=llm-gateway` | `platform.s4pc/agent=true` | **to extend** with the agent label |
| `brain-ingress` | `app=brain` | `platform.s4pc/agent=true` | **to extend** with the agent label |

**Secrets: one of each, shared**

| Secret | Created by | Mounted by | Rotation |
|--------|------------|------------|----------|
| `agent-platform-xsuaa` | ServiceBinding (BTP operator) | approuter, all agents (read-only, `/bindings/xsuaa`) | `credRotationPolicy` on the binding |
| `aicore-key` | existing | llm-gateway, brain, agents with direct AI Core use | new AI Core service key, then update the secret |
| `agent-platform-hdi` | ServiceBinding (BTP operator) | all agents (`/bindings/hdi`), HDI deploy Job | `credRotationPolicy` |
| `llm-gateway-token` | existing | all agents (`ANTHROPIC_AUTH_TOKEN`) | gateway token list (`GATEWAY_TOKENS`) |
| `agent-platform-malware` | ServiceBinding (BTP operator), X.509 credentials | all agents that accept uploads (`/bindings/malware`) | **The certificate expires yearly.** Rotate the binding before expiry. agent-kit warns 30 days ahead. |
| `dockerregistry-config` | Docker Registry module | all Deployments (`imagePullSecrets`), kaniko build | module-managed |

Additional controls: `runAsNonRoot`, `seccompProfile: RuntimeDefault`, read-only secret mounts (mode 0440), and a `ResourceQuota` and `LimitRange` on the namespace so one agent cannot starve the others.

---

## 8A. Attachment security: SAP Malware Scanning service

Agents take user uploads (Word, PDF, Excel, PowerPoint, CSV and more) and parse them, store them, or pass their text to an LLM. **Each upload must be scanned for malware before any of that happens.** The platform uses **one** SAP Malware Scanning service instance, shared by all agents through one binding, the same as XSUAA, AI Core and HDI.

### 8A.1 Upload flow

```mermaid
flowchart TB
  U["User uploads file"] --> AR["agent-approuter"]
  AR --> AG["Agent<br/>POST /api/files/..."]
  AG --> Q[("Quarantine<br/>/data/quarantine<br/>(not readable by the agent logic)")]
  Q --> SC["agent-kit scan_file()<br/>size + type pre-check"]
  SC -->|"POST /scan<br/>raw bytes, mTLS"| MWS["SAP Malware<br/>Scanning service"]
  MWS -->|"malwareDetected=false<br/>encryptedContentDetected=false"| OK["CLEAN<br/>move to accepted store<br/>→ parse / LLM / Brain"]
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
| M1 | **Scan before use.** Uploads land in a quarantine folder. Agent logic can only read the *accepted* folder, and a file moves there only with status `CLEAN`. |
| M2 | **Fail closed.** If the scan fails (error, timeout, or 429 after retries), the upload is rejected. It is never accepted unscanned. |
| M3 | **Encrypted or password-protected content is rejected by default** (`encryptedContentDetected=true`), because it could not be scanned. A per-agent exception needs security approval (D5). |
| M4 | **Check type and size before scanning.** Agents allow-list file extensions and MIME types, and compare `mimeType` from the scan with the extension. A mismatch is rejected. |
| M5 | **Share the 30-concurrent limit.** agent-kit allows at most **3 concurrent scans per pod** and retries 429 with backoff (5 attempts, 1 s → 30 s, honouring `Retry-After`), so 50 agents stay under the subaccount limit. If upload volume grows, add a central `scan-proxy` Deployment with one global queue. |
| M6 | **Record every result.** Write an `AGENT_LOG` row per file (status, `finding`, `SHA256`, `scanSize`). A rejected upload also writes an `AGENT_AUDIT_LOG` row with `LEVEL=WARN` and `MESSAGE` like `Upload rejected: malware detected (Win.Test.EICAR) in KDD.xlsx`. |
| M7 | **Keep the hash.** Store `SHA256` with the accepted file, so the same file can be recognised later and incidents can be traced. |
| M8 | **Rescan stored files.** Files kept longer than 3 days are rescanned before reuse (the same default as SAP's CAP plugin). |
| M9 | **Test with EICAR.** The onboarding smoke test (§10.3) uploads the EICAR test file and expects a rejection. |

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
* Optional: use a Work Zone **content provider** to manage the 50 tiles as code instead of by hand.

---

## 10. Build, deploy and onboarding

### 10.1 Repository layout (per agent)

```
<agent-repo>/
├─ Dockerfile                 # from the Python or Node.js template below
├─ k8s/agent.yaml             # from the template: Deployment, Service, (PVC)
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
| 1 | Agent team | Meet the runtime contract (§6): `/healthz`, relative URLs, agent-kit for user, LLM, audit and logs. |
| 2 | Agent team | Copy `Dockerfile` and `k8s/agent.yaml` from the template. Set `AGENT_NAME`, port and resources. |
| 3 | Agent team | `.\k8s\build-image.ps1 -Name <agent>` then `kubectl apply -f k8s/agent.yaml` |
| 4 | Platform | Add 1 route and 1 destination to `agent-approuter-config`, then `kubectl apply` and `rollout restart deploy/agent-approuter`. |
| 5 | Platform | Insert a row in `AGENT_REGISTRY`. Optional: add a per-agent scope and role collection to `agent-platform-xsuaa`. |
| 6 | Platform | Work Zone: create the URL app and tile, assign it to a group and role. |
| 7 | Both | Smoke test: open the tile, run once, check the `AGENT_AUDIT_LOG` row and the `AGENT_LOG` rows by `CORRELATION_ID`. Upload the **EICAR** test file and confirm it is rejected and logged. |

No new secrets, XSUAA instances, APIRules or HDI containers are created at any step.

### 10.4 Capacity planning (50 agents)

| Item | Per agent (typical) | 50 agents |
|------|---------------------|-----------|
| CPU request / limit | 250m / 1 | 12.5 vCPU requested |
| Memory request / limit | 512 Mi / 2 Gi | 25 GiB requested |
| PVC (only stateful agents) | 1–2 Gi | ≤ 100 Gi |
| Approuter | — | 1–2 replicas, 0.5 vCPU / 512 Mi each |

Size the Kyma worker pool from these numbers, plus headroom for brain, the gateway and the kaniko builds. Set a namespace `ResourceQuota` to match.

---

## 11. Current state vs. target (as of 2026-12-22)

| Area | Deployed today | Target | Action |
|------|----------------|--------|--------|
| Approuter + XSUAA | `agent-approuter` + `agent-platform-xsuaa`, scope `User`, embedded in Work Zone ✔ | same, plus optional per-agent scopes | none |
| Agent exposure | `user-story-agent` private, per-agent NetworkPolicy ✔ | label-based policy for all agents | create `agents-from-approuter`, add label |
| LLM access | User Story Agent calls AI Core **directly** (aicore-key), lists Claude deployments itself | all agents via `llm-gateway` | switch to the gateway (env change + client) |
| Audit | User Story Agent writes **SQLite** `audit.db` on its PVC | central `AGENT_AUDIT_LOG` in HDI | create `agent-platform-hdi`, deploy tables, move writes to agent-kit |
| Agent logs | stdout only | `AGENT_LOG` in HDI + Cloud Logging | via agent-kit |
| JWT handling | decoded, not validated | validated with xssec | via agent-kit |
| Images | `:latest` tag | git-SHA tags | update `build-image.ps1` + manifests |
| HDI container | none for agents (`growactive-tools-hdi` belongs to another app) | `agent-platform-hdi` (shared) | create ServiceInstance + binding |
| Malware scanning | **none**: the User Story Agent stores and parses uploads (`POST /api/files/{slot}`) **without scanning** | every upload scanned by `agent-platform-malware` before use (§8A) | create the ServiceInstance + binding; add quarantine + `scan_file()` to the upload endpoint. **High priority.** |

---

## 12. Decisions and open points

| # | Decision / question | Recommendation |
|---|---------------------|----------------|
| D1 | One audit row per run or per LLM call? | **Per run** in HDI. Per call is already kept by the gateway. |
| D2 | Separate log table per agent? | **No.** One `AGENT_LOG` table with `AGENT_NAME`, plus optional views. |
| D3 | Can agents call AI Core directly? | Only by exception (e.g. embeddings outside Brain). Default is the gateway, for budgets and one metering point. |
| D4 | Who can read audit data? | `Admin` scope sees all. Users see only their own runs (filtered by `USER_ID`). |
| D5 | Accept encrypted or password-protected uploads? | **No** by default (they can't be scanned). Exceptions only per agent, with security approval. |
| O5 | Malware Scanning service details | Confirm the offering and plan name in the subaccount's Service Marketplace, the maximum file size and timeout, and the commercial model. |
| O1 | HANA Cloud instance for `agent-platform-hdi` | Confirm which HANA Cloud instance and its allowed-connections setting. |
| O2 | Audit retention period | Confirm with compliance (proposal: 13 months audit, 90 days logs). |
| O3 | Approuter high availability | Decide whether two replicas plus an external session store are needed. |
| O4 | Agent-kit ownership | Platform team owns and versions it. Agents pin a version. |

---

## 13. References

| Topic | Source |
|-------|--------|
| SAP Malware Scanning service, developer guide | https://help.sap.com/docs/malware-scanning-service/sap-malware-scanning-service/developing-applications-with-sap-malware-scanning-service |
| SAP Malware Scanning service, catalog | https://discovery-center.cloud.sap/serviceCatalog/malware-scanning-service |
| Scan call, mTLS, response fields, 30-concurrent limit (SAP reference code) | https://github.com/cap-js/attachments (`srv/malware-scanner/malwareScanner.js`, `README.md`) |
| SAP Application Router (`xs-app.json`, `httpHeaders`, `COOKIES`) | `@sap/approuter` README (npm) |
| SAP BTP service operator (ServiceInstance / ServiceBinding on Kyma) | https://github.com/SAP/sap-btp-service-operator |
| Kyma APIRule v2, Docker Registry, Telemetry modules | https://kyma-project.io |
