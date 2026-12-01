"""Run the academic Gemini comparison against a fixed, fictitious catalog."""

import json
from dataclasses import replace

from qdrant_client import QdrantClient
from unir_rag.chain import GeminiLangChainGenerator, UnirRagChain
from unir_rag.config import RagConfig
from unir_rag.evaluation import run_academic_evaluation
from unir_rag.ingestion import FastEmbedLocalEmbeddings, KnowledgeBaseIndexer
from unir_rag.unir_client import EngagementEventRecord, EngagementOpportunityRecord


def main() -> None:
    config = replace(RagConfig.from_env(), gemini_max_retries=1)
    assert config.gemini_api_key and config.gemini_model
    event = EngagementEventRecord(
        id="demo-event-1",
        title="Oficina de observabilidade para projetos de graduação",
        description="Oficina gratuita de instrumentação de software.",
        organizer_type="UNIVERSITY",
        organizer_id="demo-university",
        location="Laboratório de Computação 2",
        starts_at="2026-12-10T17:00:00Z",
        ends_at="2026-12-10T19:00:00Z",
        category="ACADEMIC",
        capacity=30,
        registration_deadline="2026-12-09T17:00:00Z",
        registration_mode="INTERNAL_FREE",
        price=None,
        external_url=None,
        attendance_enabled=False,
        attendance_mode=None,
        status="ACTIVE",
    )
    events = [
        event,
        replace(
            event,
            id="demo-event-2",
            title="Mostra de protótipos de automação",
            location="Hall do ICET",
            description="Exposição gratuita de protótipos, com visitação aberta.",
        ),
        replace(
            event,
            id="demo-event-3",
            title="Verificação técnica CQRS",
            location="Sala de demonstração",
            description="Registro sintético para verificar projeção de eventos.",
        ),
    ]
    opportunity = EngagementOpportunityRecord(
        id="demo-opportunity-1",
        title="Voluntariado em acessibilidade de materiais de aula",
        description="Atividade de extensão sobre contraste, legendas e navegação por teclado.",
        publisher_type="PROFESSOR",
        publisher_id="demo-publisher",
        category="EXTENSAO",
        deadline="2026-12-15T23:59:00Z",
        external_url="https://example.org/voluntariado",
        status="ACTIVE",
    )
    opportunities = [
        opportunity,
        replace(
            opportunity,
            id="demo-opportunity-2",
            title="Monitoria de laboratório de algoritmos",
            description="Monitoria para turmas introdutórias de Algoritmos.",
            category="MONITORIA",
            external_url="https://example.org/monitoria",
        ),
    ]
    qdrant = QdrantClient(location=":memory:")
    indexer = KnowledgeBaseIndexer(
        qdrant,
        FastEmbedLocalEmbeddings(config.embedding_model, config.embedding_dimension),
        "unir_audit_fixture",
    )
    indexer.index_records(events, opportunities)
    generator = GeminiLangChainGenerator(config.gemini_api_key, config.gemini_model)
    result = run_academic_evaluation(UnirRagChain(config, indexer, generator))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
