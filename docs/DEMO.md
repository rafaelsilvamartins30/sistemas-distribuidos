# Demonstração técnica da UNIR pelo terminal

Use o cluster local `kind-unir-local`, com Docker Desktop ativo, `kubectl`, `curl` e Python 3. Execute os alvos na raiz. `make k8s-demo` reaproveita o cluster e os volumes. Use `UNIR_K8S_REBUILD=true make k8s-demo` após mudar o código. A alternativa Compose usa `make docker-demo` e `make docker-demo-saga`. Os alvos com `reset` apagam dados locais.

## Sequência para a apresentação

| Conceito | Comando | O que observar |
| --- | --- | --- |
| Orquestração, descoberta e bancos por domínio | `kubectl -n unir get pods,svc,pvc,ingress` e `make k8s-verify` | Os quatro PostgreSQL de domínio têm serviços e volumes próprios. O tráfego público entra pelo Ingress, é roteado pelo Gateway e chega ao BFF. |
| REST, HATEOAS, CQRS e Saga | `make demo-saga` | O POST retorna o recurso com links. O GET começa a enxergar a projeção. A recusa simulada retorna HTTP 422, preserva `PENDING_PAYMENT` e `PENDING` e deixa a inscrição sem credencial. Após nova tentativa bem-sucedida, a inscrição chega a `CONFIRMED` e o Access disponibiliza a credencial. |
| Compensação em três serviços | Mesmo `make demo-saga` | O cancelamento institucional deve terminar com `CANCELLED_BY_EVENT` no Engagement, `REFUNDED` no Payment e credencial `CANCELLED` sem ação no Access. O roteiro retorna erro se a convergência exceder o prazo. |
| Escala manual e distribuição | `make k8s-scale-demo` | O script altera de uma para três réplicas, envia requisições pelo Gateway, exige tráfego em mais de um pod e restaura uma réplica. Os logs comprovam distribuição no intervalo observado. |
| Recuperação do BFF | `kubectl -n unir rollout restart deploy/web-bff` seguido de `kubectl -n unir rollout status deploy/web-bff --timeout=120s` e `make k8s-verify` | Novo pod pronto e rota novamente acessível. |
| Qualidade | `make ci`, `make infra`, `make security` | Apresente a saída efetiva e os testes executados ou omitidos pelo ambiente. |

Se uma etapa falhar, confira `kubectl -n unir get events --sort-by=.lastTimestamp` e `kubectl -n unir logs deploy/NOME --tail=100`. Para falhas após reinício, verifique primeiro a prontidão do banco e do broker de cada serviço. Reexecute a Saga após recuperar o ambiente. Cada execução cria um evento próprio.

## Evidências complementares

- **Saga esportiva.** Execute `python3 scripts/audit-sports-saga.py` contra o cluster ativo (`UNIR_DEMO_BASE_URL=http://localhost:18080`). O roteiro cria uma temporada paga, confirma equipe e entrada de parceiro sem cobrança duplicada, confirma free agent e cancela a temporada exigindo estorno (`REFUNDED`) de ambas as cobranças.
- **Outbox.** No kind local descartável, execute `UNIR_VERIFY_BROKER_OUTAGE=true make k8s-verify`. O roteiro deixa o broker com zero réplicas durante a criação, exige a escrita no PostgreSQL com uma linha pendente e ausência inicial no MongoDB. Em seguida, restaura o broker, exige a marcação do mesmo ID e verifica a projeção. Se o roteiro for interrompido e a restauração falhar, execute `kubectl -n unir scale deploy/rabbitmq --replicas=1` e aguarde o rollout.
- **CQRS.** Execute `UNIR_VERIFY_CQRS_ONLY=true UNIR_VERIFY_CQRS_RUNS=20 make k8s-verify`. O roteiro verifica o MongoDB após cada escrita e imprime o intervalo do agendador da Outbox, o tempo HTTP, o tempo até confirmação da publicação e o tempo até observar a versão no MongoDB. Calcule mediana, mínimo e máximo por operação e guarde as amostras.
- **Payment.** Após a Saga, use o ID da inscrição na projeção para localizar o agregado. Liste `payment_events` por versão e compare com `charge_projections`. O replay em `Store.RebuildProjection` altera a tabela derivada e pertence a um banco isolado de teste. Para demonstrar o contrato exercitado com SQL simulado, rode `cd payment && go test -v ./internal/payment -run TestRebuildProjection`.
- **RAG.** Use o token de usuário obtido no Keycloak no endpoint público abaixo. Em uma execução com catálogo indexado e Gemini sem chave, procure `FALLBACK_RETRIEVAL_ONLY` e examine a pertinência das fontes. O smoke só consulta o Gemini com `UNIR_VERIFY_REMOTE_RAG=true`. A avaliação interna em `POST /api/v1/rag/evaluate` pode ser acessada via port-forward na porta 8090 com token de administrador. Cada bateria faz dez consultas mais eventuais retentativas. Compare latência de geração entre pares com geração bem-sucedida e avalie a pertinência das fontes e as afirmações de cada resposta.

```bash
curl -fsS http://localhost:18080/api/v1/web/rag/query \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"question":"Quais eventos gratuitos de tecnologia estão disponíveis?", "top_k":4}'
```

Para repetir a bateria local da auditoria, use as mesmas perguntas e o mesmo índice do serviço. A variável vazia vale apenas para o processo de teste dentro do pod.

```bash
kubectl -n unir exec -i deploy/ai-rag -- env GEMINI_API_KEY= python - <<'PY'
import json
from qdrant_client import QdrantClient
from unir_rag.chain import GeminiLangChainGenerator, UnirRagChain
from unir_rag.config import RagConfig
from unir_rag.evaluation import run_academic_evaluation
from unir_rag.ingestion import FastEmbedLocalEmbeddings, KnowledgeBaseIndexer

cfg = RagConfig.from_env()
assert not cfg.gemini_api_key
indexer = KnowledgeBaseIndexer(
    qdrant=QdrantClient(url=cfg.qdrant_url),
    embeddings=FastEmbedLocalEmbeddings(cfg.embedding_model, cfg.embedding_dimension),
    collection_name=cfg.qdrant_collection,
)
generator = GeminiLangChainGenerator(api_key="", model_name=cfg.gemini_model)
print(json.dumps(run_academic_evaluation(UnirRagChain(cfg, indexer, generator)),
                 ensure_ascii=False, indent=2))
PY
```

## Estudo para a arguição

1. Leia `docs/ARCHITECTURE.md` com `compose.yaml` aberto. Siga uma requisição do Gateway ao Web BFF e estude `/api/v1/web/me/tickets` em `web-bff/src/server.ts`. Esse handler consulta Engagement e Access em paralelo e junta os registros pelo ID da inscrição.
2. Abra `RegistrationService`, `PaymentConfirmationService` e `EventCancellationService` no Engagement. Localize o bloqueio da linha do evento, a escrita de estado e a gravação da Outbox. Em `payment/internal/payment/store.go`, compare `Process`, `ConfirmSimulatedPayment` e `ProcessRegistrationCancelledByEvent`. Em `access/src/attendance.rs`, acompanhe a criação da credencial e sua invalidação por cancelamento.
3. Compare os dois publicadores de Outbox. Identifique quando a transação termina, quando o broker confirma e quando o registro é dado como publicado. Explique por que pode ocorrer reentrega e quais efeitos a deduplicação protege.
4. Leia `EventService.getEvent`, `EventProjectionConsumer` e `EventProjectionStore` para explicar a leitura eventual e a verificação de versão. Compare o rebuild a partir do PostgreSQL do Engagement com o replay de eventos financeiros no Payment.
5. Leia `ingestion.py`, `UnirRagChain`, `GeminiLangChainGenerator.generate` e `evaluation.py`. Identifique o que roda localmente, o que depende do Gemini e como a `StructuredTool` `search_live_events` é vinculada ao modelo via `bind_tools` em uma única rodada controlada (sem agente autônomo). Explique por que a relevância de um documento, a citação de um ID e a correção da resposta são verificações diferentes.


Para a avaliação RAG V2, configure `GEMINI_API_KEY` no ambiente e execute, a partir de `ai-rag/`:

```bash
uv run python ../scripts/audit-rag-demo.py --review-sheet /tmp/unir-v2-revisao.json > /tmp/unir-v2-resultados.json
```

A bateria executa 45 consultas, com até uma retentativa por consulta. Envie apenas a planilha de revisão a dois avaliadores e mantenha o relatório de resultados com a chave das respostas até ambos concluírem a correção. O relatório identifica os casos de fallback. Respostas com fallback ficam fora da revisão pareada de factualidade.
