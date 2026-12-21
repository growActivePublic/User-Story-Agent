<#
Build a container image INSIDE the Kyma cluster and push it to the built-in registry.
No Docker needed on your machine and nothing is exposed publicly.

  .\k8s\build-image.ps1 -Name user-story-agent                      # app  (Dockerfile in repo root)
  .\k8s\build-image.ps1 -Name agent-approuter -Tree HEAD:k8s/approuter   # shared approuter

Only COMMITTED files are sent (git archive), so commit first. Requires: kubectl logged in (KUBECONFIG set).
Result: localhost:32137/<Name>:latest  (the address the cluster nodes pull from).
#>
param(
  [Parameter(Mandatory)][string]$Name,
  [string]$Tree = "HEAD",
  [string]$Namespace = "s4pc"
)
$ErrorActionPreference = "Continue"   # kaniko writes progress to stderr; real failures are caught via exit codes below
$pod = "build-$Name"
$tar = Join-Path $env:TEMP "$pod.tar"

git archive --format=tar $Tree -o $tar
if ($LASTEXITCODE) { throw "git archive failed for '$Tree'" }

kubectl -n $Namespace delete pod $pod --ignore-not-found | Out-Null
@"
apiVersion: v1
kind: Pod
metadata: { name: $pod, namespace: $Namespace }
spec:
  restartPolicy: Never
  containers:
    - name: kaniko
      image: gcr.io/kaniko-project/executor:v1.23.2-debug
      command: ["/busybox/sleep", "3600"]
      volumeMounts:
        - { name: ctx, mountPath: /workspace }
        - { name: reg, mountPath: /kaniko/.docker/config.json, subPath: .dockerconfigjson, readOnly: true }
      resources: { requests: { cpu: 500m, memory: 1Gi }, limits: { cpu: "2", memory: 4Gi } }
  volumes:
    - { name: ctx, emptyDir: {} }
    - { name: reg, secret: { secretName: dockerregistry-config } }
"@ | kubectl apply -f - | Out-Null

try {
  kubectl -n $Namespace wait --for=condition=Ready pod/$pod --timeout=180s
  if ($LASTEXITCODE) { throw "build pod did not start" }
  Push-Location (Split-Path $tar)   # kubectl cp mistakes "C:" for a pod name, so use a relative path
  try { kubectl -n $Namespace cp (Split-Path $tar -Leaf) "${pod}:/workspace/ctx.tar" } finally { Pop-Location }
  kubectl -n $Namespace exec $pod -- /busybox/sh -c "cd /workspace && tar -xf ctx.tar && rm ctx.tar"
  kubectl -n $Namespace exec $pod -- /kaniko/executor --context=dir:///workspace --dockerfile=Dockerfile `
    --destination=dockerregistry.docker-registry.svc.cluster.local:5000/${Name}:latest --insecure --skip-tls-verify
  if ($LASTEXITCODE) { throw "kaniko build failed" }
  Write-Host "Built and pushed: localhost:32137/${Name}:latest"
} finally {
  kubectl -n $Namespace delete pod $pod --ignore-not-found --wait=false | Out-Null
  Remove-Item $tar -ErrorAction SilentlyContinue
}
