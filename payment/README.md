# Payment (`payment`)

Serviço de domínio responsável pelo **ciclo de vida de cobranças e estornos** de inscrições pagas (eventos e campeonatos esportivos) da UNIR.

- **Stack:** Go 1.27 + PostgreSQL próprio (`payment-db` / `unir_payment`) + RabbitMQ (`unir.events`).
- **Acesso:** interno no Kubernetes (`ClusterIP` `payment:8080`), acessado pelo `Web BFF` e por filas RabbitMQ.

---

## Como funciona e singularidades

1. **PIX simulado — NÃO há integração bancária real:**
   - O serviço define a interface `PixProvider`, mas a única implementação conectada é **`SimulatedPixProvider`**.
   - Ele gera códigos e recibos fictícios de forma determinística (chave de idempotência = `registrationId`), **não chama nenhum banco ou PSP externo** e **não movimenta dinheiro real**.
   - A confirmação do pagamento ocorre por ação explícita do usuário em `POST /api/v1/payments/{registrationId}/confirm` (habilitada somente quando `PAYMENT_ENV=local|test` e `PAYMENT_SIMULATED_CONFIRMATION_ENABLED=true`).
2. **Event Sourcing + Projeção + Outbox na mesma transação:**
   - As transições financeiras são gravadas de forma *append-only* no PostgreSQL. O histórico inclui criação, confirmação, expiração, cancelamento e resultados de estorno.
   - A transação que grava o evento também atualiza `charge_projections` e grava a mensagem de integração quando aplicável. Os consumidores registram os identificadores processados para tratar reentregas.
   - `Store.RebuildProjection` reconstrói a projeção em ordem de versão por agregado. `TestRebuildProjectionPostgres` compara as projeções e o histórico em sete estados em banco isolado, indicado por `UNIR_PAYMENT_REPLAY_TEST_DATABASE_URL`. A validação cobre cancelamento, expiração, falha do provedor e retentativa de estorno. O projeto ainda não expõe um comando de rebuild para operação concorrente.
3. **Participação na Saga Coreografada (pagamento e estorno):**
   - Consome `RegistrationPaymentRequested` v1 da fila `payment.registration-requests` (criando cobrança `PENDING` ou `EXPIRED` se `paymentDeadlineAt` já venceu).
   - Publica `PaymentConfirmed` v1 (`payment.charge.confirmed.v1`) quando confirmado.
   - Consome `RefundRequested` v1 da fila `payment.refund-requests` (acionado por cancelamento de evento, cancelamento de campeonato ou pagamento fora da janela), processa estorno idempotente (`unir-full-refund:<chargeId>`) até `REFUNDED` e publica `RefundSucceeded` / `RefundFailed`.

---

## Endpoints e contratos

- `GET /health` — conectividade com `payment-db`.
- `GET /api/v1/payments/me` — lista as cobranças do titular do JWT (validação RS256 completa).
- `POST /api/v1/payments/{registrationId}/confirm` — confirma cobrança PIX simulada do próprio usuário e usa o relógio do servidor para `paidAt`. Envie `{"simulateDecline":true}` para simular a recusa de uma tentativa. O HTTP 422 mantém a cobrança pendente e preserva o histórico financeiro e a Outbox.
- **Contratos detalhados:**
  - [Saga Coreografada (Pagamentos, Confirmação e Estorno)](../docs/SAGA.md)
  - [RegistrationPaymentRequested v1](../docs/contracts/registration-payment-requested-v1.md)
  - [PaymentConfirmed v1](../docs/contracts/payment-confirmed-v1.md)
  - [Fluxo de Estorno v1](../docs/contracts/refund-flow-v1.md)

---

## Qualidade

```sh
make payment
# ou dentro de payment/:
make quality   # gofmt, go vet, golangci-lint, go test e go build
```
