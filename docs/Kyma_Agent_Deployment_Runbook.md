# Deploy an AI agent to SAP BTP Kyma

This runbook works for any agent. Each agent gets its **own approuter and its own XSUAA**. All agents reuse the existing `aicore-key` secret (SAP AI Core) and the `dockerregistry-config` secret (Kyma Docker Registry).

## Rules

- The namespace is shared. Create or change only your agent's objects (named below). Never touch other objects, especially `aicore-key`, `dockerregistry-config`, `default-deny-ingress`, or another agent's approuter or XSUAA.
- Never print or commit secret values. To check a secret, list its key names only.
- If a name already exists in the namespace or the subaccount, stop and pick another name.
- Get approval before you commit, delete anything, or create billable services.

## What the agent must provide

1. A `Dockerfile` in the repo root that builds the agent image and runs it as a non-root user (UID 1000).
2. An HTTP server on one port (`__PORT__`) with a health endpoint (`__HEALTH__`, for example `/healthz`).
3. Relative URLs in the UI. The app is served under `/__APP__/`, so absolute paths such as `/api` break.
4. LLM calls through SAP AI Core, using the service key mounted at `/etc/aicore/key.json` (fields `url`, `clientid`, `clientsecret`, `serviceurls.AI_API_URL`) and `AICORE_RESOURCE_GROUP`.
5. User identity taken from the forwarded `Authorization: Bearer <JWT>` header (`email`, `user_name` and `given_name`/`family_name` claims). The agent needs no login code of its own.

## Parameters

Replace these placeholders in the YAML below.

| Placeholder | Example | Notes |
|---|---|---|
| `__NS__` | `s4pc` | Target namespace |
| `__DOMAIN__` | `<cluster>.kyma.ondemand.com` | `kubectl -n kyma-system get gateways.networking.istio.io kyma-gateway -o jsonpath='{.spec.servers[0].hosts}'` |
| `__APP__` | `user-story-agent` | Agent name in lowercase with hyphens. Used for the image, Deployment, Service and URL prefix. |
| `__AGENT__` | `UserStoryAgent` | Agent name in CamelCase, used in the role collection name |
| `__PORT__` | `8000` | Container port |
| `__HEALTH__` | `/healthz` | Health endpoint |
| `__REG__` | `localhost:32137` | Pull address: the `pullRegAddr` key of `dockerregistry-config` |

Derived names:
- approuter: `__APP__-approuter`
- XSUAA instance, binding and secret: `__APP__-xsuaa`
- `xsappname`: `__APP__`
- host: `__APP__.__DOMAIN__`
- role collection: `Z___AGENT___User`

The URL is `https://__APP__.__DOMAIN__/__APP__/` (keep the trailing slash).

## 1. Prerequisites

- You need `kubectl` with the kubelogin plugin, and a kubeconfig for the cluster. If the browser login times out when an agent runs `kubectl`, log in once yourself in a terminal; kubelogin caches the token.
- The `services.cloud.sap.com` and `apirules.gateway.kyma-project.io` CRDs must exist.
- `aicore-key` (key `key.json`) and `dockerregistry-config` must exist in `__NS__`.
- You need `build-image.ps1` and `approuter/Dockerfile` in your repo's `k8s/` folder. Copy both from the platform repo if your repo doesn't have them.

## 2. Manifests

Create these files in the agent repo under `k8s/kyma/`.

**`xsuaa.yaml`**
```yaml
apiVersion: services.cloud.sap.com/v1
kind: ServiceInstance
metadata: { namespace: __NS__, name: __APP__-xsuaa }
spec:
  serviceOfferingName: xsuaa
  servicePlanName: application
  externalName: __APP__-xsuaa
  parameters:
    xsappname: __APP__
    tenant-mode: dedicated
    scopes: [{ name: "$XSAPPNAME.User", description: "Use __APP__" }]
    role-templates: [{ name: User, scope-references: ["$XSAPPNAME.User"] }]
    role-collections: [{ name: Z___AGENT___User, role-template-references: ["$XSAPPNAME.User"] }]
    oauth2-configuration:
      credential-types: [binding-secret]
      token-validity: 3600
      redirect-uris: ["https://__APP__.__DOMAIN__/**"]
---
apiVersion: services.cloud.sap.com/v1
kind: ServiceBinding
metadata: { namespace: __NS__, name: __APP__-xsuaa }
spec: { serviceInstanceName: __APP__-xsuaa, secretName: __APP__-xsuaa }
```

**`app.yaml`**
```yaml
apiVersion: apps/v1
kind: Deployment
metadata: { namespace: __NS__, name: __APP__, labels: { app: __APP__ } }
spec:
  replicas: 1
  selector: { matchLabels: { app: __APP__ } }
  template:
    metadata: { labels: { app: __APP__ } }
    spec:
      imagePullSecrets: [{ name: dockerregistry-config }]
      securityContext: { runAsNonRoot: true, runAsUser: 1000, fsGroup: 1000 }
      containers:
        - name: app
          image: __REG__/__APP__:latest
          ports: [{ containerPort: __PORT__ }]
          env:
            - { name: AICORE_KEY_FILE, value: /etc/aicore/key.json }
            - { name: AICORE_RESOURCE_GROUP, value: growactivaite }
            # add the agent's own non-secret settings here
          volumeMounts:
            - { name: aicore-key, mountPath: /etc/aicore, readOnly: true }
          readinessProbe: { httpGet: { path: __HEALTH__, port: __PORT__ }, initialDelaySeconds: 5 }
          livenessProbe: { httpGet: { path: __HEALTH__, port: __PORT__ }, initialDelaySeconds: 15, periodSeconds: 20 }
          resources: { requests: { cpu: 250m, memory: 512Mi }, limits: { cpu: "1", memory: 2Gi } }
      volumes:
        - { name: aicore-key, secret: { secretName: aicore-key, defaultMode: 288 } }   # 0440, readable via fsGroup
---
apiVersion: v1
kind: Service
metadata: { namespace: __NS__, name: __APP__ }
spec: { selector: { app: __APP__ }, ports: [{ port: __PORT__, targetPort: __PORT__ }] }
---
apiVersion: networking.k8s.io/v1      # only this agent's approuter may reach it
kind: NetworkPolicy
metadata: { namespace: __NS__, name: __APP__-ingress }
spec:
  podSelector: { matchLabels: { app: __APP__ } }
  policyTypes: [Ingress]
  ingress: [{ from: [{ podSelector: { matchLabels: { app: __APP__-approuter } } }], ports: [{ port: __PORT__, protocol: TCP }] }]
```

If the agent must keep files on disk, add a `PersistentVolumeClaim` and mount it, then set `strategy: { type: Recreate }` and keep `replicas: 1`.

**`approuter.yaml`**
```yaml
apiVersion: v1
kind: ConfigMap
metadata: { namespace: __NS__, name: __APP__-approuter-config }
data:
  xs-app.json: |
    { "authenticationMethod": "route", "sessionTimeout": 60,
      "routes": [ { "source": "^/__APP__/(.*)$", "target": "$1", "destination": "__APP__",
                    "authenticationType": "xsuaa", "scope": "$XSAPPNAME.User", "csrfProtection": false } ] }
  httpHeaders: |
    [ { "Content-Security-Policy": "frame-ancestors 'self' https://*.cloud.sap https://*.hana.ondemand.com https://*.build.cloud.sap" } ]
  destinations: |
    [ { "name": "__APP__", "url": "http://__APP__.__NS__.svc.cluster.local:__PORT__", "timeout": 900000, "forwardAuthToken": true } ]
---
apiVersion: apps/v1
kind: Deployment
metadata: { namespace: __NS__, name: __APP__-approuter, labels: { app: __APP__-approuter } }
spec:
  replicas: 1                      # sessions are in memory
  selector: { matchLabels: { app: __APP__-approuter } }
  template:
    metadata: { labels: { app: __APP__-approuter } }
    spec:
      imagePullSecrets: [{ name: dockerregistry-config }]
      securityContext: { runAsNonRoot: true, runAsUser: 1000, seccompProfile: { type: RuntimeDefault } }
      containers:
        - name: approuter
          image: __REG__/__APP__-approuter:latest
          ports: [{ containerPort: 5000 }]
          env:
            - { name: PORT, value: "5000" }
            - { name: SERVICE_BINDING_ROOT, value: /bindings }
            - { name: SEND_XFRAMEOPTIONS, value: "false" }           # Work Zone iframe
            - { name: COOKIES, value: '{"SameSite":"None"}' }         # never add "Secure"
            - { name: httpHeaders, valueFrom: { configMapKeyRef: { name: __APP__-approuter-config, key: httpHeaders } } }
            - { name: destinations, valueFrom: { configMapKeyRef: { name: __APP__-approuter-config, key: destinations } } }
          volumeMounts:
            - { name: config, mountPath: /app/xs-app.json, subPath: xs-app.json, readOnly: true }
            - { name: xsuaa, mountPath: /bindings/__APP__-xsuaa, readOnly: true }
          readinessProbe: { tcpSocket: { port: 5000 }, initialDelaySeconds: 5 }
          resources: { requests: { cpu: 100m, memory: 256Mi }, limits: { cpu: 500m, memory: 512Mi } }
      volumes:
        - { name: config, configMap: { name: __APP__-approuter-config } }
        - { name: xsuaa, secret: { secretName: __APP__-xsuaa } }
---
apiVersion: v1
kind: Service
metadata: { namespace: __NS__, name: __APP__-approuter }
spec: { selector: { app: __APP__-approuter }, ports: [{ port: 5000, targetPort: 5000 }] }
---
apiVersion: gateway.kyma-project.io/v2     # noAuth is correct: the approuter does the login
kind: APIRule
metadata: { namespace: __NS__, name: __APP__-approuter }
spec:
  hosts: ["__APP__.__DOMAIN__"]
  gateway: kyma-system/kyma-gateway
  service: { name: __APP__-approuter, port: 5000 }
  timeout: 900
  rules: [{ path: "/{**}", methods: [GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS], noAuth: true }]
---
apiVersion: networking.k8s.io/v1      # only the Istio ingress gateway may reach the approuter
kind: NetworkPolicy
metadata: { namespace: __NS__, name: __APP__-approuter-ingress }
spec:
  podSelector: { matchLabels: { app: __APP__-approuter } }
  policyTypes: [Ingress]
  ingress:
    - from: [{ namespaceSelector: { matchLabels: { kubernetes.io/metadata.name: istio-system } },
               podSelector: { matchLabels: { app: istio-ingressgateway } } }]
      ports: [{ port: 5000, protocol: TCP }]
```

Before you continue, check the files: `kubectl apply --dry-run=server -f k8s/kyma/`.

## 3. Build the images

The images are built in the cluster with kaniko; no local Docker is needed. `build-image.ps1` takes only **committed** files, so commit first.

```powershell
.\k8s\build-image.ps1 -Name __APP__           -Namespace __NS__
.\k8s\build-image.ps1 -Name __APP__-approuter -Namespace __NS__ -Tree HEAD:k8s/approuter
```

Each build takes a few minutes and ends with `Built and pushed: ...`. Kaniko writes progress to stderr, so red text is not an error.

## 4. Deploy

```powershell
kubectl apply -f k8s/kyma/xsuaa.yaml
kubectl -n __NS__ wait --for=condition=Ready serviceinstance/__APP__-xsuaa servicebinding/__APP__-xsuaa --timeout=300s
kubectl apply -f k8s/kyma/app.yaml -f k8s/kyma/approuter.yaml
kubectl -n __NS__ rollout status deploy/__APP__ --timeout=300s
kubectl -n __NS__ rollout status deploy/__APP__-approuter --timeout=300s
```

## 5. Verify

- Both pods show `1/1 Running`, and the APIRule status is `Ready`.
- `curl -s -o /dev/null -w "%{http_code}" https://__APP__.__DOMAIN__/__APP__/` returns `302`, a redirect to the XSUAA login.
- In the browser, after you log in, the agent UI opens and its LLM calls work.

## 6. Manual steps

- In the BTP cockpit, assign the role collection `Z___AGENT___User` to users (Security → Users).
- Optional: add a Work Zone URL tile pointing to `https://__APP__.__DOMAIN__/__APP__/`.

## Update and remove

- **Code change:** commit, rebuild the agent image, then run `kubectl -n __NS__ rollout restart deploy/__APP__`.
- **Approuter config change:** apply `approuter.yaml`, then run `rollout restart deploy/__APP__-approuter`. The approuter reads its config only at start.
- **Remove:** run `kubectl delete -f k8s/kyma/`. This removes only this agent's objects, including any PVC and its data.

## Known issues

| Symptom | Fix |
|---|---|
| `kubectl` hangs or shows `authcode-browser ... deadline exceeded` | Log in once yourself in a terminal |
| Approuter fails to start | `httpHeaders` must be an env var, not in xs-app.json, and `COOKIES` must not contain `Secure` |
| `redirect_uri` error at login | `redirect-uris` must match the agent's host |
| `403` after login | Assign the role collection |
| `503` / `upstream connect error` | Check the NetworkPolicy `from` labels |
| Assets or API calls return 404 | Use relative URLs in the UI, and open the URL with its trailing slash |
| `ImagePullBackOff` | `__REG__` is wrong, or `imagePullSecrets` is missing |
| Build doesn't include the latest change | Commit before you build |
| Long LLM calls cut off after about 60 s | Keep APIRule `timeout: 900` and destination `timeout: 900000` |
