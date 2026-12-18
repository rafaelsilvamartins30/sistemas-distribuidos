#!/usr/bin/env bash
set -euo pipefail

# Demonstração ao vivo da Saga Coreografada (caminho feliz pago + compensação por cancelamento)
# e medição da defasagem do CQRS (PostgreSQL -> RabbitMQ -> MongoDB) + HATEOAS.
# Funciona contra Docker Compose (GATEWAY_URL=http://localhost:18084, KEYCLOAK_URL=http://localhost:18081)
# ou Kubernetes local (GATEWAY_URL=http://localhost:18080, KEYCLOAK_URL=http://localhost:18080).

GATEWAY_URL="${GATEWAY_URL:-http://localhost:18080}"
KEYCLOAK_URL="${KEYCLOAK_URL:-$GATEWAY_URL}"
DEMO_USER="${DEMO_USER:-admin@gmail.com}"
DEMO_PASSWORD="${DEMO_PASSWORD:-}"
if [[ -z "$DEMO_PASSWORD" && -f "config/local-demo-accounts.json" ]]; then
  DEMO_PASSWORD="$(python3 -c 'import json; d=json.load(open("config/local-demo-accounts.json")); print(d.get("accounts", d).get("admin", {}).get("password", ""))' 2>/dev/null || true)"
fi
if [[ -z "$DEMO_PASSWORD" ]]; then
  echo "Defina DEMO_USER e DEMO_PASSWORD (ou rode 'make k8s-demo' / 'make docker-demo' para gerar config/local-demo-accounts.json)." >&2
  exit 1
fi

authenticate() {
  curl -fsS -X POST "$KEYCLOAK_URL/realms/unir/protocol/openid-connect/token" \
    -H "Content-Type: application/x-www-form-urlencoded" \
    --data-urlencode grant_type=password --data-urlencode client_id=unir-web \
    --data-urlencode "username=$DEMO_USER" --data-urlencode "password=$DEMO_PASSWORD" \
    | python3 -c "import sys, json; print(json.load(sys.stdin)['access_token'])"
}

echo "==> 1. Autenticando no Keycloak ($KEYCLOAK_URL) como $DEMO_USER..."
TOKEN="$(authenticate)"

echo "==> 2. Consultando contexto de organizador no Campus..."
ORG_JSON="$(curl -fsS -H "Authorization: Bearer $TOKEN" "$GATEWAY_URL/api/v1/web/events/organizer-contexts")"
ORG_TYPE="$(echo "$ORG_JSON" | python3 -c "import sys, json; items=json.load(sys.stdin)['items']; print(items[0]['organizerType'])")"
ORG_ID="$(echo "$ORG_JSON" | python3 -c "import sys, json; items=json.load(sys.stdin)['items']; print(items[0]['organizerId'])")"
echo "    Organizador: $ORG_TYPE ($ORG_ID)"

echo "==> 3. Criando evento pago com presença habilitada (Write Model PostgreSQL)..."
read -r STARTS_AT ENDS_AT DEADLINE < <(python3 -c '
from datetime import datetime, timedelta, timezone
now = datetime.now(timezone.utc).replace(microsecond=0)
start = now + timedelta(days=2)
print(start.isoformat(), (start + timedelta(hours=3)).isoformat(), (now + timedelta(days=1)).isoformat())
')
NOW_MS="$(python3 -c 'import time; print(int(time.time()*1000))')"
EVENT_JSON="$(curl -fsS -X POST "$GATEWAY_URL/api/v1/web/events" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d "{
    \"title\": \"Demo Saga GCC129 ${NOW_MS}\",
    \"description\": \"Evento pago para demonstrar Saga coreografada, compensação e CQRS.\",
    \"organizerType\": \"${ORG_TYPE}\",
    \"organizerId\": \"${ORG_ID}\",
    \"location\": \"Auditório Central UFLA\",
    \"startsAt\": \"${STARTS_AT}\",
    \"endsAt\": \"${ENDS_AT}\",
    \"category\": \"TECH\",
    \"capacity\": 50,
    \"registrationDeadline\": \"${DEADLINE}\",
    \"registrationMode\": \"INTERNAL_PAID\",
    \"price\": 2500,
    \"attendanceEnabled\": true,
    \"attendanceMode\": \"ORGANIZER_SCANS_PARTICIPANT\"
  }")"
WRITE_DONE_MS="$(python3 -c 'import time; print(int(time.time()*1000))')"
echo "    HTTP POST: $((WRITE_DONE_MS - NOW_MS)) ms."
EVENT_ID="$(echo "$EVENT_JSON" | python3 -c "import sys, json; print(json.load(sys.stdin)['id'])")"
echo "    Evento criado: $EVENT_ID"
echo "    Links HATEOAS retornados:"
echo "$EVENT_JSON" | python3 -c "import sys, json; print(json.dumps(json.load(sys.stdin).get('_links', {}), indent=4))"

echo "==> 4. Medindo defasagem do CQRS (aguardando projeção no MongoDB)..."
CQRS_FOUND=false
for i in $(seq 1 60); do
  if curl -fsS -H "Authorization: Bearer $TOKEN" "$GATEWAY_URL/api/v1/web/events/$EVENT_ID" >/dev/null 2>&1; then
    FOUND_MS="$(python3 -c 'import time; print(int(time.time()*1000))')"
    LAG_MS="$((FOUND_MS - NOW_MS))"
    echo "    Do início do POST à primeira consulta bem-sucedida: ${LAG_MS} ms."
    echo "    Do retorno do POST à primeira consulta bem-sucedida: $((FOUND_MS - WRITE_DONE_MS)) ms."
    CQRS_FOUND=true
    break
  fi
  sleep 0.5
done
if [[ "$CQRS_FOUND" != 'true' ]]; then
  echo 'O evento não apareceu no Read Model MongoDB dentro do prazo.' >&2
  exit 1
fi

echo "==> 5. Iniciando Saga (inscrição paga -> Outbox -> RabbitMQ -> Payment)..."
REG_JSON="$(curl -fsS -X POST "$GATEWAY_URL/api/v1/web/events/$EVENT_ID/registrations" \
  -H "Authorization: Bearer $TOKEN")"
REG_ID="$(echo "$REG_JSON" | python3 -c "import sys, json; print(json.load(sys.stdin)['id'])")"
REG_STATUS="$(echo "$REG_JSON" | python3 -c "import sys, json; print(json.load(sys.stdin)['status'])")"
echo "    Inscrição $REG_ID criada com status: $REG_STATUS"
if [[ "$REG_STATUS" != 'PENDING_PAYMENT' ]]; then
  echo "Esperado PENDING_PAYMENT." >&2
  exit 1
fi

ticket_state() {
  curl -fsS -H "Authorization: Bearer $TOKEN" \
    "$GATEWAY_URL/api/v1/web/me/tickets?eventId=$EVENT_ID" \
    | python3 -c 'import json, sys; row = next((r for r in json.load(sys.stdin)["items"] if r["id"] == sys.argv[1]), {}); ticket = row.get("attendance") or {}; print(row.get("status", ""), ticket.get("status", ""), ticket.get("action") is None)' "$REG_ID"
}

charge_state() {
  curl -fsS -H "Authorization: Bearer $TOKEN" "$GATEWAY_URL/api/v1/web/payments/me" \
    | python3 -c 'import json,sys; print(next((c["status"] for c in json.load(sys.stdin)["items"] if c["referenceId"] == sys.argv[1]), ""))' "$REG_ID"
}

echo "==> 6. Aguardando cobrança PENDING no serviço Payment..."
CHARGE_STATUS=''
for i in $(seq 1 60); do
  CHARGE_STATUS="$(charge_state)"
  if [[ "$CHARGE_STATUS" == "PENDING" ]]; then
    echo "    Cobrança criada no Payment com status: $CHARGE_STATUS"
    break
  fi
  sleep 0.5
done
if [[ "$CHARGE_STATUS" != 'PENDING' ]]; then
  echo "Payment não recebeu a cobrança (estado observado: '${CHARGE_STATUS:-ausente}')." >&2
  exit 1
fi

if [[ "${DEMO_SAGA_EXPIRY:-false}" == true ]]; then
  # Run only on the separate audit cluster: suspending Engagement stops all
  # consumers in that namespace, while Payment and RabbitMQ keep running.
  [[ "$(kubectl config current-context)" == 'kind-unir-audit-clean' ]]
  [[ "$(kubectl -n unir get deploy/engagement -o jsonpath='{.spec.replicas}')" == 1 ]]
  restore_engagement() {
    kubectl -n unir scale deploy/engagement --replicas=1
    kubectl -n unir rollout status deploy/engagement --timeout=180s
  }
  trap restore_engagement EXIT
  kubectl -n unir scale deploy/engagement --replicas=0
  kubectl -n unir rollout status deploy/engagement --timeout=120s
  curl -fsS -X POST "$GATEWAY_URL/api/v1/web/payments/$REG_ID/confirm" \
    -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{}' >/dev/null
  [[ "$(charge_state)" == PAID ]]
  CONFIRMATION_QUEUED=false
  for i in $(seq 1 20); do
    if kubectl -n unir exec deploy/rabbitmq -- rabbitmqctl -q list_queues name messages_ready consumers \
      | awk '$1 == "engagement.payment-events" && $2 >= 1 && $3 == 0 { found=1 } END { exit !found }'; then
      CONFIRMATION_QUEUED=true
      break
    fi
    sleep 1
  done
  [[ "$CONFIRMATION_QUEUED" == true ]]
  WAIT_SECONDS="$(python3 -c '
import datetime, json, math, sys
deadline = datetime.datetime.fromisoformat(json.loads(sys.argv[1])["reservationExpiresAt"].replace("Z", "+00:00"))
print(max(0, math.ceil((deadline - datetime.datetime.now(datetime.timezone.utc)).total_seconds()) + 2))
' "$REG_JSON")"
  echo "Pagamento PAID com confirmação enfileirada. Aguardando ${WAIT_SECONDS}s pela expiração real da reserva."
  sleep "$WAIT_SECONDS"
  restore_engagement
  trap - EXIT
  TOKEN="$(authenticate)"
  for i in $(seq 1 90); do
    if [[ "$(charge_state)" == REFUNDED && "$(ticket_state)" == 'PAYMENT_EXPIRED  True' ]]; then
      echo 'Reserva PAYMENT_EXPIRED, cobrança REFUNDED e ausência de credencial.'
      exit 0
    fi
    sleep 1
  done
  echo "Compensação por expiração incompleta: $(charge_state) / $(ticket_state)." >&2
  exit 1
fi

echo "==> 7. Simulando recusa antes de tentar novamente..."
DECLINE_STATUS="$(curl -sS -o /dev/null -w '%{http_code}' -X POST \
  "$GATEWAY_URL/api/v1/web/payments/$REG_ID/confirm" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"simulateDecline":true}')"
[[ "$DECLINE_STATUS" == 422 ]]
[[ "$(charge_state)" == PENDING ]]
[[ "$(ticket_state)" == 'PENDING_PAYMENT  True' ]]
echo "    Recusa HTTP 422: cobrança PENDING, inscrição PENDING_PAYMENT e credencial ausente."

echo "==> 8. Confirmando pagamento PIX simulado (Payment -> RabbitMQ -> Engagement -> Access)..."
curl -fsS -X POST "$GATEWAY_URL/api/v1/web/payments/$REG_ID/confirm" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{}' >/dev/null

HAS_TICKET=false
for i in $(seq 1 60); do
  read -r registration ticket no_action <<< "$(ticket_state)"
  if [[ "$registration" == 'CONFIRMED' && "$ticket" == 'ELIGIBLE' ]]; then
    HAS_TICKET=true
    echo "    Inscrição CONFIRMED e credencial Access: $ticket."
    break
  fi
  sleep 0.5
done
if [[ "$HAS_TICKET" != 'true' ]]; then
  echo "Nenhum ticket do Access foi emitido para a inscrição $REG_ID." >&2
  exit 1
fi

echo "==> 9. Provocando COMPENSAÇÃO: cancelando o evento pago..."
curl -fsS -X DELETE -H "Authorization: Bearer $TOKEN" "$GATEWAY_URL/api/v1/web/events/$EVENT_ID" >/dev/null
echo "    Evento cancelado. Aguardando estorno automático (RefundRequested -> Payment -> REFUNDED)..."

for i in $(seq 1 40); do
  FINAL_STATUS="$(charge_state)"
  if [[ "$FINAL_STATUS" == "REFUNDED" && "$(ticket_state)" == 'CANCELLED_BY_EVENT CANCELLED True' ]]; then
    echo "    Compensação concluída: cobrança REFUNDED, inscrição CANCELLED_BY_EVENT e credencial CANCELLED sem ação."
    exit 0
  fi
  sleep 0.5
done

echo "Compensação incompleta. Payment: ${FINAL_STATUS:-ausente}. Engagement e Access: $(ticket_state)." >&2
exit 1
