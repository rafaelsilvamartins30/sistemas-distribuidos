#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
NAMESPACE="unir"
INGRESS_URL="http://localhost:${UNIR_K8S_PORT:-18080}"

restore_single_web_bff_replica() {
  if kubectl -n "$NAMESPACE" get deployment/web-bff >/dev/null 2>&1; then
    kubectl -n "$NAMESPACE" scale deployment/web-bff --replicas=1 >/dev/null || true
    kubectl -n "$NAMESPACE" rollout status deployment/web-bff --timeout=120s >/dev/null || true
  fi
}
trap restore_single_web_bff_replica EXIT

obtain_token() {
  python3 - "$ROOT" "$INGRESS_URL" <<'PY'
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

root = Path(sys.argv[1])
ingress_url = sys.argv[2]
accounts = json.loads((root / "config" / "local-demo-accounts.json").read_text(encoding="utf-8"))["accounts"]
user = accounts.get("aluno1") or accounts["admin"]

data = urllib.parse.urlencode({
    "grant_type": "password",
    "client_id": "unir-web",
    "username": user["email"],
    "password": user["password"],
}).encode("utf-8")
req = urllib.request.Request(
    f"{ingress_url}/realms/unir/protocol/openid-connect/token",
    data=data,
    headers={"Content-Type": "application/x-www-form-urlencoded"},
)
with urllib.request.urlopen(req, timeout=10) as resp:
    payload = json.loads(resp.read().decode("utf-8"))
print(payload["access_token"])
PY
}

echo "=== 1. Ensuring web-bff starts with 1 replica ==="
kubectl -n "$NAMESPACE" scale deployment/web-bff --replicas=1
kubectl -n "$NAMESPACE" rollout status deployment/web-bff --timeout=120s
kubectl -n "$NAMESPACE" get pods -l app.kubernetes.io/name=web-bff -o wide

TOKEN="$(obtain_token)"
echo "Verifying 1-replica request through Ingress -> Gateway -> Web BFF -> Engagement..."
curl -fsS -H "Authorization: Bearer $TOKEN" "$INGRESS_URL/api/v1/web/events?page=0&size=5" >/dev/null
echo "1-replica request succeeded."

echo ""
echo "=== 2. Scaling web-bff from 1 -> 3 replicas ==="
kubectl -n "$NAMESPACE" scale deployment/web-bff --replicas=3
kubectl -n "$NAMESPACE" rollout status deployment/web-bff --timeout=120s

echo ""
echo "=== 3. Three healthy web-bff pods ==="
kubectl -n "$NAMESPACE" get pods -l app.kubernetes.io/name=web-bff -o wide

SINCE_TIME="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
RUN_ID="$(python3 -c 'import uuid; print(uuid.uuid4())')"
sleep 1

echo ""
echo "=== 4. Sending 18 requests via Ingress -> Gateway -> Web BFF ==="
for i in $(seq 1 18); do
  curl -fsS -H "Authorization: Bearer $TOKEN" "$INGRESS_URL/api/v1/web/events?page=0&size=2&scaleRun=$RUN_ID&req=$i" >/dev/null
done

echo ""
echo "=== 5. Verifiable evidence of request distribution across pods ==="
PODS=()
while IFS= read -r pod_name; do
  [[ -n "$pod_name" ]] && PODS+=("$pod_name")
done < <(kubectl -n "$NAMESPACE" get pods -l app.kubernetes.io/name=web-bff -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}')

PODS_HIT=0
TOTAL_HITS=0
for pod in "${PODS[@]}"; do
  logs="$(kubectl -n "$NAMESPACE" logs "$pod" --since-time="$SINCE_TIME")"
  matching="$(printf '%s\n' "$logs" | grep -F "scaleRun=$RUN_ID&req=" | grep -F '"msg":"incoming request"' || true)"
  count="$(printf '%s\n' "$matching" | grep -c . || true)"
  echo "Pod $pod handled $count requests:"
  printf '%s\n' "$matching" | sed -n '1,2p'
  TOTAL_HITS=$((TOTAL_HITS + count))
  if (( count > 0 )); then
    PODS_HIT=$((PODS_HIT + 1))
  fi
done

echo "Distinct web-bff pods that served traffic: ${PODS_HIT}/${#PODS[@]}"
if (( PODS_HIT < 2 )); then
  echo "ERROR: Traffic was not distributed across multiple pods!" >&2
  exit 1
fi
if (( TOTAL_HITS != 18 )); then
  echo "ERROR: Expected exactly 18 matching requests, found $TOTAL_HITS." >&2
  exit 1
fi

echo ""
echo "=== 6. Scaling web-bff back to 1 replica ==="
kubectl -n "$NAMESPACE" scale deployment/web-bff --replicas=1
kubectl -n "$NAMESPACE" rollout status deployment/web-bff --timeout=120s
kubectl -n "$NAMESPACE" get pods -l app.kubernetes.io/name=web-bff -o wide
