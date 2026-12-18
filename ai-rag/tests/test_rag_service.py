"""Deterministic test suite for the UNIR AI/RAG service."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from unir_rag.api import create_app
from unir_rag.auth import IdentityProviderUnavailable, InvalidAccessToken
from unir_rag.chain import (
    GeminiLangChainGenerator,
    LlmGenerationResult,
    NonRetryableLlmError,
    TransientLlmError,
)
from unir_rag.config import RagConfig, estimate_cost_usd
from unir_rag.ingestion import DeterministicMultilingualEmbeddings
from unir_rag.tools import build_search_live_events_tool
from unir_rag.unir_client import UnirEngagementClient

SAMPLE_EVENTS: list[dict[str, Any]] = [
    {
        "id": "fcbeea6b-369a-5e58-aa9a-0e5e366340f3",
        "title": "Demonstração local — Mostra estudantil de software",
        "description": "Mostra de engenharia de software e sistemas distribuídos com inscrição gratuita.",
        "organizerType": "DEPARTMENT",
        "organizerId": "af272b7f-015b-5daa-8556-13a6a1ab3e0b",
        "imageUrl": None,
        "location": "Laboratório de demonstração ICET",
        "startsAt": "2027-04-14T13:00:00Z",
        "endsAt": "2027-04-14T17:00:00Z",
        "category": "ACADEMIC",
        "capacity": 60,
        "registrationDeadline": "2027-04-12T23:59:00Z",
        "registrationMode": "INTERNAL_FREE",
        "price": None,
        "externalUrl": None,
        "attendanceEnabled": False,
        "attendanceMode": None,
        "status": "ACTIVE",
        "createdAt": "2026-11-18T12:00:00Z",
    },
    {
        "id": "e1316386-73ea-504a-8e29-f1ee2e6a9303",
        "title": "Demonstração local — Oficina de prototipação",
        "description": "Atividade prática sobre prototipação com inscrição paga via Pix.",
        "organizerType": "DEPARTMENT",
        "organizerId": "af272b7f-015b-5daa-8556-13a6a1ab3e0b",
        "imageUrl": None,
        "location": "Sala de demonstração ICET",
        "startsAt": "2027-01-25T14:00:00Z",
        "endsAt": "2027-01-25T17:00:00Z",
        "category": "ACADEMIC",
        "capacity": 40,
        "registrationDeadline": "2027-01-23T23:59:00Z",
        "registrationMode": "INTERNAL_PAID",
        "price": 2500,
        "externalUrl": None,
        "attendanceEnabled": False,
        "attendanceMode": None,
        "status": "ACTIVE",
        "createdAt": "2026-11-18T12:00:00Z",
    },
    {
        "id": "cf001b74-a49e-5031-912f-8c24d4d642ff",
        "title": "Demonstração local — Grupo de leitura e debate",
        "description": "Encontro cultural gratuito de leitura e debate na biblioteca.",
        "organizerType": "UNIVERSITY",
        "organizerId": "00000000-0000-4000-8000-000000000001",
        "imageUrl": None,
        "location": "Biblioteca de demonstração",
        "startsAt": "2027-02-10T16:00:00Z",
        "endsAt": "2027-02-10T18:00:00Z",
        "category": "CULTURE",
        "capacity": 35,
        "registrationDeadline": "2027-02-09T23:59:00Z",
        "registrationMode": "INTERNAL_FREE",
        "price": None,
        "externalUrl": None,
        "attendanceEnabled": True,
        "attendanceMode": "ORGANIZER_SCANS_PARTICIPANT",
        "status": "ACTIVE",
        "createdAt": "2026-11-18T12:00:00Z",
    },
    {
        "id": "2b3632ac-7f27-50c3-8f45-bccbe9aa9a5d",
        "title": "Demonstração local — Introdução a jogos de tabuleiro",
        "description": "Atividade esportiva e recreativa de integração com jogos de tabuleiro.",
        "organizerType": "ACADEMIC_ENTITY",
        "organizerId": "7c28d2cd-af5d-53fa-a4b9-6596b0ddd568",
        "imageUrl": None,
        "location": "Sala multiuso de demonstração",
        "startsAt": "2027-02-24T18:00:00Z",
        "endsAt": "2027-02-24T20:00:00Z",
        "category": "COMMUNITY",
        "capacity": 24,
        "registrationDeadline": "2027-02-23T23:59:00Z",
        "registrationMode": "INTERNAL_FREE",
        "price": None,
        "externalUrl": None,
        "attendanceEnabled": False,
        "attendanceMode": None,
        "status": "ACTIVE",
        "createdAt": "2026-11-18T12:00:00Z",
    },
]

SAMPLE_OPPORTUNITIES: list[dict[str, Any]] = [
    {
        "id": "2c8d3eb2-4b02-520e-942c-7e5ab4b0a208",
        "title": "Demonstração local — Bolsa de iniciação científica em dados",
        "description": "Pesquisa aplicada em ciência de dados e aprendizado de máquina.",
        "publisherType": "DEPARTMENT",
        "publisherId": "af272b7f-015b-5daa-8556-13a6a1ab3e0b",
        "category": "RESEARCH",
        "deadline": "2027-03-01T23:59:00Z",
        "externalUrl": "https://example.org/unir-demo/oportunidades/ic-dados",
        "imageUrl": None,
        "createdAt": "2026-11-18T12:00:00Z",
        "status": "ACTIVE",
    },
    {
        "id": "10000000-0000-4000-8000-000000000009",
        "title": "Estágio em Engenharia de Software & Sistemas Distribuídos",
        "description": "Desenvolvimento de microsserviços e APIs REST.",
        "publisherType": "ACADEMIC_ENTITY",
        "publisherId": "7c28d2cd-af5d-53fa-a4b9-6596b0ddd568",
        "category": "INTERNSHIP",
        "deadline": "2027-06-30T23:59:00Z",
        "externalUrl": "https://example.org/unir-demo/oportunidades/estagio-software",
        "imageUrl": None,
        "createdAt": "2026-11-18T12:00:00Z",
        "status": "ACTIVE",
    },
]


class FakeTokenValidator:
    """Accept only the opaque user/admin tokens selected for these endpoint tests."""

    def verify(self, token: str) -> dict[str, Any]:
        if token == "valid.admin.token":
            return {
                "sub": "admin-1",
                "azp": "unir-web",
                "realm_access": {"roles": ["USER", "PLATFORM_ADMIN"]},
            }
        if token != "valid.jwt.token":
            raise InvalidAccessToken("invalid test token")
        return {"sub": "user-1", "azp": "unir-web", "realm_access": {"roles": ["USER"]}}


class FakeServiceTokenProvider:
    """Provide a distinct client-credentials token to Engagement during sync tests."""

    def get_token(self) -> str:
        return "service-account.jwt.token"


class UnavailableTokenValidator:
    """Model Keycloak signing-key lookup being unavailable."""

    def verify(self, token: str) -> dict[str, Any]:
        _ = token
        raise IdentityProviderUnavailable("Keycloak is unavailable")


class UnavailableServiceTokenProvider:
    """Model Keycloak client-credentials token issuance being unavailable."""

    def get_token(self) -> str:
        raise IdentityProviderUnavailable("Keycloak is unavailable")


class DeterministicFakeGeminiGenerator:
    """Fake LLM generator that synthesizes grounded answers from the provided context."""

    def __init__(
        self,
        fail_transient_times: int = 0,
        always_fail_transient: bool = False,
        fail_non_retryable: bool = False,
    ) -> None:
        self.fail_transient_times = fail_transient_times
        self.always_fail_transient = always_fail_transient
        self.fail_non_retryable = fail_non_retryable
        self.calls = 0
        self.bound_tool_names: list[str] = []

    @property
    def model_name(self) -> str:
        return "gemini-2.5-flash"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float,
        tools: list[Any] | None = None,
    ) -> LlmGenerationResult:
        _ = (system_prompt, timeout_seconds)
        self.calls += 1
        self.bound_tool_names = [tool.name for tool in (tools or [])]
        if self.fail_non_retryable:
            raise NonRetryableLlmError("GEMINI_API_KEY is invalid or missing")
        if self.always_fail_transient or self.calls <= self.fail_transient_times:
            raise TransientLlmError(f"Simulated transient Gemini timeout on attempt #{self.calls}")

        tool_results: list[dict[str, Any]] = []
        if tools:
            raw = tools[0].invoke(
                {
                    "query": None,
                    "category": None,
                    "free_only": "gratuit" in user_prompt.lower(),
                    "max_results": 5,
                }
            )
            if isinstance(raw, list):
                tool_results = [item for item in raw if isinstance(item, dict)]

        if "<contexto_recuperado>" not in user_prompt:
            text = (
                "Sem acesso ao contexto recuperado da base da UNIR, não posso informar "
                "identificadores, datas ou locais específicos de eventos e oportunidades."
            )
        else:
            context = user_prompt.split("<contexto_recuperado>", 1)[1].split(
                "</contexto_recuperado>", 1
            )[0]
            lines = [
                line.strip()
                for line in context.splitlines()
                if line.strip() and not line.strip().startswith("--- Fonte")
            ]
            summary = " | ".join(lines[:10])
            text = f"Com base nos registros oficiais da UNIR: {summary}"

        return LlmGenerationResult(
            text=text,
            prompt_tokens=160,
            completion_tokens=60,
            total_tokens=220,
            model_name=self.model_name,
            tool_results=tool_results,
        )


def build_mock_engagement_client(
    events: list[dict[str, Any]] | None = None,
    opportunities: list[dict[str, Any]] | None = None,
) -> UnirEngagementClient:
    ev_list = SAMPLE_EVENTS if events is None else events
    opp_list = SAMPLE_OPPORTUNITIES if opportunities is None else opportunities

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return httpx.Response(401, json={"detail": "Missing bearer token"})
        if request.url.path == "/api/v1/events":
            return httpx.Response(
                200,
                json={
                    "items": ev_list,
                    "page": 0,
                    "size": 50,
                    "totalElements": len(ev_list),
                    "totalPages": 1,
                },
            )
        if request.url.path == "/api/v1/opportunities":
            return httpx.Response(
                200,
                json={
                    "items": opp_list,
                    "page": 0,
                    "size": 50,
                    "totalElements": len(opp_list),
                    "totalPages": 1,
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport, base_url="http://engagement.test")
    return UnirEngagementClient(base_url="http://engagement.test", http_client=http_client)


def build_test_client(
    llm: DeterministicFakeGeminiGenerator | None = None,
    events: list[dict[str, Any]] | None = None,
    opportunities: list[dict[str, Any]] | None = None,
    token_validator: Any | None = None,
    service_token_provider: Any | None = None,
) -> tuple[TestClient, DeterministicFakeGeminiGenerator]:
    fake_llm = llm or DeterministicFakeGeminiGenerator()
    cfg = RagConfig(
        engagement_url="http://engagement.test",
        qdrant_url=":memory:",
        qdrant_collection="unir_test_knowledge",
        gemini_api_key="test-only-key",
        gemini_timeout_seconds=2.0,
        gemini_max_retries=2,
        gemini_retry_base_delay_seconds=0.01,
        sync_token="test-sync-token",
    )
    app = create_app(
        config=cfg,
        qdrant_client=QdrantClient(location=":memory:"),
        embeddings=DeterministicMultilingualEmbeddings(),
        llm_generator=fake_llm,
        engagement_client=build_mock_engagement_client(events, opportunities),
        token_validator=token_validator or FakeTokenValidator(),
        service_token_provider=service_token_provider or FakeServiceTokenProvider(),
    )
    return TestClient(app), fake_llm


def test_health_and_authentication_protection() -> None:
    client, _ = build_test_client()

    live = client.get("/health/live")
    assert live.status_code == 200
    assert live.json() == {"service": "ai-rag", "status": "ok"}

    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["indexedPoints"] == 0

    assert client.post("/api/v1/rag/ingest").status_code == 401
    assert client.post("/api/v1/rag/query", json={"question": "Quais eventos?"}).status_code == 401
    assert client.get("/api/v1/rag/tools/live-events").status_code == 401
    assert client.post("/api/v1/rag/evaluate").status_code == 401
    assert (
        client.post(
            "/api/v1/rag/query",
            headers={"Authorization": "Bearer arbitrary.token.value"},
            json={"question": "Quais eventos?"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/rag/query",
            headers={"X-RAG-Sync-Token": "test-sync-token"},
            json={"question": "Quais eventos?"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/rag/ingest", headers={"Authorization": "Bearer valid.jwt.token"}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/rag/ingest", headers={"X-RAG-Sync-Token": "wrong-sync-token"}
        ).status_code
        == 401
    )


def test_identity_provider_unavailability_fails_closed() -> None:
    query_client, _ = build_test_client(token_validator=UnavailableTokenValidator())
    unavailable_query = query_client.post(
        "/api/v1/rag/query",
        headers={"Authorization": "Bearer valid.jwt.token"},
        json={"question": "Quais eventos acadêmicos estão disponíveis?"},
    )
    assert unavailable_query.status_code == 503

    ingest_client, _ = build_test_client(service_token_provider=UnavailableServiceTokenProvider())
    unavailable_ingest = ingest_client.post(
        "/api/v1/rag/ingest", headers={"X-RAG-Sync-Token": "test-sync-token"}
    )
    assert unavailable_ingest.status_code == 503


def test_idempotent_ingestion_and_stale_cancelled_removal() -> None:
    events = list(SAMPLE_EVENTS)
    cfg = RagConfig(
        engagement_url="http://engagement.test",
        qdrant_url=":memory:",
        qdrant_collection="unir_idempotency_test",
        gemini_api_key="test-key",
        gemini_retry_base_delay_seconds=0.01,
        sync_token="test-sync-token",
    )
    qdrant = QdrantClient(location=":memory:")
    embeddings = DeterministicMultilingualEmbeddings()

    app1 = create_app(
        config=cfg,
        qdrant_client=qdrant,
        embeddings=embeddings,
        llm_generator=DeterministicFakeGeminiGenerator(),
        engagement_client=build_mock_engagement_client(events, SAMPLE_OPPORTUNITIES),
        service_token_provider=FakeServiceTokenProvider(),
    )
    client1 = TestClient(app1)
    headers = {"X-RAG-Sync-Token": "test-sync-token"}

    first = client1.post("/api/v1/rag/ingest", headers=headers)
    assert first.status_code == 200
    assert first.json()["events_indexed"] == 4
    assert first.json()["opportunities_indexed"] == 2
    assert first.json()["collection_point_count"] == 6

    second = client1.post("/api/v1/rag/ingest", headers=headers)
    assert second.status_code == 200
    assert second.json()["collection_point_count"] == 6
    assert second.json()["stale_points_removed"] == 0

    updated_events = list(SAMPLE_EVENTS[:-1])
    app2 = create_app(
        config=cfg,
        qdrant_client=qdrant,
        embeddings=embeddings,
        llm_generator=DeterministicFakeGeminiGenerator(),
        engagement_client=build_mock_engagement_client(updated_events, SAMPLE_OPPORTUNITIES),
        service_token_provider=FakeServiceTokenProvider(),
    )
    client2 = TestClient(app2)
    third = client2.post("/api/v1/rag/ingest", headers=headers)
    assert third.status_code == 200
    assert third.json()["events_indexed"] == 3
    assert third.json()["stale_points_removed"] == 1
    assert third.json()["collection_point_count"] == 5


def test_rag_query_and_langchain_live_events_tool() -> None:
    client, fake_llm = build_test_client()
    sync_headers = {"X-RAG-Sync-Token": "test-sync-token"}
    headers = {"Authorization": "Bearer valid.jwt.token"}

    client.post("/api/v1/rag/ingest", headers=sync_headers)

    query_resp = client.post(
        "/api/v1/rag/query",
        headers=headers,
        json={
            "question": "Quais eventos gratuitos de software estão disponíveis?",
            "top_k": 3,
            "use_live_tool": True,
        },
    )
    assert query_resp.status_code == 200
    body = query_resp.json()
    assert body["generation_status"] == "GENERATED"
    assert body["fallback_used"] is False
    assert len(body["sources"]) == 3
    assert len(body["live_tool_results"]) >= 1
    assert all(item["registrationMode"] == "INTERNAL_FREE" for item in body["live_tool_results"])
    assert body["estimated_cost_usd"] == estimate_cost_usd(160, 60)
    assert fake_llm.calls == 1
    assert fake_llm.bound_tool_names == ["search_live_events"]

    tool_resp = client.get(
        "/api/v1/rag/tools/live-events?q=software&free_only=true",
        headers=headers,
    )
    assert tool_resp.status_code == 200
    tool_body = tool_resp.json()
    assert tool_body["tool"] == "search_live_events"
    assert tool_body["count"] == 1
    assert tool_body["items"][0]["id"] == "fcbeea6b-369a-5e58-aa9a-0e5e366340f3"


def test_gemini_retry_with_backoff_recovers_from_transient_failures() -> None:
    flaky_llm = DeterministicFakeGeminiGenerator(fail_transient_times=2)
    client, _ = build_test_client(llm=flaky_llm)
    sync_headers = {"X-RAG-Sync-Token": "test-sync-token"}
    headers = {"Authorization": "Bearer valid.jwt.token"}

    client.post("/api/v1/rag/ingest", headers=sync_headers)
    resp = client.post(
        "/api/v1/rag/query",
        headers=headers,
        json={"question": "Qual o valor da oficina de prototipação?"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["generation_status"] == "GENERATED"
    assert data["fallback_used"] is False
    assert data["attempts"] == 3
    assert flaky_llm.calls == 3


def test_gemini_unavailability_triggers_explicit_fallback_with_retrieved_sources() -> None:
    down_llm = DeterministicFakeGeminiGenerator(always_fail_transient=True)
    client, _ = build_test_client(llm=down_llm)
    sync_headers = {"X-RAG-Sync-Token": "test-sync-token"}
    headers = {"Authorization": "Bearer valid.jwt.token"}

    client.post("/api/v1/rag/ingest", headers=sync_headers)
    resp = client.post(
        "/api/v1/rag/query",
        headers=headers,
        json={"question": "Existem bolsas de iniciação científica em dados?"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["generation_status"] == "FALLBACK_RETRIEVAL_ONLY"
    assert data["fallback_used"] is True
    assert data["attempts"] == 3
    assert "AVISO DE FALLBACK" in data["answer"]
    assert data["fallback_reason"] == "provedor temporariamente indisponível"
    assert "Transient" not in data["answer"]
    assert len(data["sources"]) > 0
    assert data["estimated_cost_usd"] == 0.0


def test_academic_evaluation_compares_five_questions_baseline_vs_rag() -> None:
    client, _ = build_test_client()
    sync_headers = {"X-RAG-Sync-Token": "test-sync-token"}
    user_headers = {"Authorization": "Bearer valid.jwt.token"}
    admin_headers = {"Authorization": "Bearer valid.admin.token"}

    client.post("/api/v1/rag/ingest", headers=sync_headers)
    assert client.post("/api/v1/rag/evaluate", headers=user_headers).status_code == 403
    eval_resp = client.post("/api/v1/rag/evaluate", headers=admin_headers)
    assert eval_resp.status_code == 200
    report = eval_resp.json()
    assert report["questionCount"] == 5
    assert report["pricingReference"]["model"] == "gemini-2.5-flash"
    assert len(report["comparisons"]) == 5

    for comp in report["comparisons"]:
        assert comp["baseline"]["mode"] == "baseline"
        assert comp["baseline"]["retrieved_sources"] == []
        assert comp["rag"]["mode"] == "rag"
        assert len(comp["rag"]["retrieved_sources"]) > 0
        assert comp["rag"]["cited_source_ids_count"] >= 1
        assert "Factualidade não avaliada automaticamente" in comp["rag"]["factual_analysis"]
        assert "não comprova suporte factual" in comp["rag"]["unsupported_or_missing_evidence_note"]


def test_academic_catalog_control_includes_documents_outside_top_k() -> None:
    from langchain_core.documents import Document

    from unir_rag.chain import UnirRagChain
    from unir_rag.evaluation import BENCHMARK_QUESTIONS_V1, run_academic_evaluation
    from unir_rag.ingestion import KnowledgeBaseIndexer

    catalog = [
        Document(
            page_content=f"Título: Evento {i}\nID: evento-{i}",
            metadata={"record_id": f"evento-{i}", "source_type": "EVENT"},
        )
        for i in range(3)
    ]
    generator = DeterministicFakeGeminiGenerator()
    indexer = KnowledgeBaseIndexer(
        QdrantClient(location=":memory:"), DeterministicMultilingualEmbeddings(), "audit_control"
    )
    chain = UnirRagChain(RagConfig(top_k=1), indexer, generator)

    # The empty vector index makes any unintended lookup in catalog mode observable.
    report = run_academic_evaluation(chain, BENCHMARK_QUESTIONS_V1[:1], catalog=catalog)
    comparison = report["comparisons"][0]
    assert generator.calls == 3
    assert comparison["baseline"]["retrieved_sources"] == []
    assert comparison["rag"]["retrieved_sources"] == []
    assert [source["record_id"] for source in comparison["catalog"]["retrieved_sources"]] == [
        "evento-0",
        "evento-1",
        "evento-2",
    ]


def test_extract_response_text_handles_gemini_3_content_blocks() -> None:
    from unir_rag.chain import extract_response_text

    assert extract_response_text("  Resposta simples  ") == "Resposta simples"
    assert (
        extract_response_text(
            [
                {"type": "text", "text": "Linha 1", "extras": {"signature": "secret-sig"}},
                {"type": "reasoning", "text": "pensamento interno"},
                {"type": "text", "text": "Linha 2"},
            ]
        )
        == "Linha 1\nLinha 2"
    )


def test_gemini_generator_binds_tools_and_executes_single_tool_round() -> None:
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.runnables import RunnableLambda

    class FakeChatModel:
        def __init__(self) -> None:
            self.bound_names: list[str] = []
            self.final_messages: list[Any] = []

        def bind_tools(self, tools: list[Any]) -> RunnableLambda[Any, AIMessage]:
            self.bound_names = [t.name for t in tools]

            def _first_call(prompt_value: Any) -> AIMessage:
                assert len(prompt_value.to_messages()) == 2
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_live_1",
                            "name": "search_live_events",
                            "args": {"query": "software", "free_only": True, "max_results": 5},
                        }
                    ],
                    usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
                )

            return RunnableLambda(_first_call)

        def invoke(self, messages: list[Any]) -> AIMessage:
            self.final_messages = messages
            return AIMessage(
                content="Encontrado [ID: fcbeea6b-369a-5e58-aa9a-0e5e366340f3].",
                usage_metadata={"input_tokens": 180, "output_tokens": 30, "total_tokens": 210},
            )

    fake_model = FakeChatModel()
    generator = GeminiLangChainGenerator(api_key="test-key", model_name="gemini-3.5-flash")
    generator._build_chat_model = lambda _timeout: fake_model  # type: ignore[method-assign]

    tool = build_search_live_events_tool(
        build_mock_engagement_client(),
        "valid.jwt.token",
    )
    result = generator.generate(
        system_prompt="Use search_live_events quando necessário.",
        user_prompt="Quais eventos gratuitos de software existem?",
        timeout_seconds=10.0,
        tools=[tool],
    )

    assert fake_model.bound_names == ["search_live_events"]
    assert any(
        isinstance(msg, ToolMessage) and msg.tool_call_id == "call_live_1"
        for msg in fake_model.final_messages
    )
    assert len(result.tool_results) == 1
    assert result.tool_results[0]["id"] == "fcbeea6b-369a-5e58-aa9a-0e5e366340f3"
    assert result.prompt_tokens == 280
    assert result.completion_tokens == 50
    assert result.total_tokens == 330
    assert "fcbeea6b-369a-5e58-aa9a-0e5e366340f3" in result.text
