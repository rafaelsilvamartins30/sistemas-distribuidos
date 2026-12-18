"""Run the academic Gemini comparison against a fixed, fictitious catalog."""

import argparse
import json
import random
from dataclasses import replace
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import QdrantClient

from unir_rag.chain import GeminiLangChainGenerator, UnirRagChain
from unir_rag.config import RagConfig
from unir_rag.evaluation import BENCHMARK_QUESTIONS_V1, BenchmarkQuestion, run_academic_evaluation
from unir_rag.ingestion import (
    FastEmbedLocalEmbeddings,
    KnowledgeBaseIndexer,
    build_event_document,
    build_opportunity_document,
)
from unir_rag.unir_client import EngagementEventRecord, EngagementOpportunityRecord


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-sheet", type=Path, help="Export anonymized answers for reviewers")
    args = parser.parse_args()
    if args.review_sheet and args.review_sheet.exists():
        parser.error(f"A planilha já existe: {args.review_sheet}")
    config = replace(RagConfig.from_env(), gemini_max_retries=1, top_k=3)
    if not config.gemini_api_key:
        parser.error("GEMINI_API_KEY é necessária para a avaliação remota")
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
        replace(
            event,
            id="demo-event-4",
            title="Oficina de prototipação",
            description="Laboratório introdutório de prototipação eletrônica.",
            registration_mode="INTERNAL_PAID",
            registration_deadline="2026-12-08T17:00:00Z",
            price=2500,
        ),
        replace(
            event,
            id="demo-event-5",
            title="Roda de leitura e extensão",
            description="Leitura e debate de contos brasileiros.",
            location="Biblioteca do campus",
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
        replace(
            opportunity,
            id="demo-opportunity-3",
            title="Bolsa de iniciação científica em dados abertos",
            description="Pesquisa sobre qualidade de dados públicos.",
            category="PESQUISA",
            external_url="https://example.org/bolsa-dados",
        ),
    ]
    events = [
        replace(item, id=str(uuid5(NAMESPACE_URL, f"urn:unir:audit:{item.id}"))) for item in events
    ]
    opportunities = [
        replace(item, id=str(uuid5(NAMESPACE_URL, f"urn:unir:audit:{item.id}")))
        for item in opportunities
    ]
    qdrant = QdrantClient(location=":memory:")
    indexer = KnowledgeBaseIndexer(
        qdrant,
        FastEmbedLocalEmbeddings(config.embedding_model, config.embedding_dimension),
        "unir_audit_fixture",
    )
    indexer.index_records(events, opportunities)
    generator = GeminiLangChainGenerator(config.gemini_api_key, config.gemini_model)
    catalog = [build_event_document(item) for item in events]
    catalog.extend(build_opportunity_document(item) for item in opportunities)
    additional_cases = (
        ("Onde acontece a Mostra de protótipos de automação?", ("Hall do ICET",), "EVENT"),
        (
            "Em que modalidade a Oficina de observabilidade recebe inscrições?",
            ("gratuit",),
            "EVENT",
        ),
        ("Até quando posso me inscrever na Oficina de observabilidade?", ("2026-12-09",), "EVENT"),
        (
            "Qual é o link de inscrição da Monitoria de laboratório de algoritmos?",
            ("example.org/monitoria",),
            "OPPORTUNITY",
        ),
        ("Qual é o prazo do Voluntariado em acessibilidade?", ("2026-12-15",), "OPPORTUNITY"),
        ("A Mostra de protótipos é paga?", ("gratuit",), "EVENT"),
        ("O catálogo informa se a Mostra é acessível para cadeira de rodas?", (), "EVENT"),
        ("Há algum evento de astronomia cadastrado?", (), "EVENT"),
        (
            "Qual oportunidade aborda navegação por teclado e qual é seu link?",
            ("example.org/voluntariado",),
            "OPPORTUNITY",
        ),
        (
            "Onde acontecem a Oficina de observabilidade e a Verificação técnica CQRS?",
            ("Laboratório de Computação 2", "Sala de demonstração"),
            "EVENT",
        ),
    )
    questions = BENCHMARK_QUESTIONS_V1 + tuple(
        BenchmarkQuestion(f"Q{i}", question, keywords, (source_type,))
        for i, (question, keywords, source_type) in enumerate(additional_cases, start=6)
    )
    questions = tuple(
        replace(item, question=f"Considere o catálogo em 1º de dezembro de 2026. {item.question}")
        for item in questions
    )
    result = run_academic_evaluation(
        UnirRagChain(config, indexer, generator), questions, catalog=catalog
    )
    result["benchmarkVersion"] = "v2"
    result["catalogSize"] = len(catalog)
    result["ragTopK"] = config.top_k
    if args.review_sheet:
        answers = [
            {
                "question": row["question"],
                "questionId": row["question_id"],
                "mode": mode,
                "answer": row[mode]["answer"],
            }
            for row in result["comparisons"]
            if all(row[mode]["generation_status"] == "GENERATED" for mode in ("catalog", "rag"))
            for mode in ("catalog", "rag")
        ]
        random.SystemRandom().shuffle(answers)
        result["reviewKey"] = {str(i): row.pop("mode") for i, row in enumerate(answers, 1)}
        sheet = {
            "catalog": [doc.page_content for doc in catalog],
            "answers": [
                {"id": i, **row, "factual": None, "complete": None, "notes": ""}
                for i, row in enumerate(answers, 1)
            ],
        }
        with args.review_sheet.open("x", encoding="utf-8") as output:
            json.dump(sheet, output, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
