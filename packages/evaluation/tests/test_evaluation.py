"""Harness de avaliação (ticket #30): dataset, métricas por modo e gate de regressão."""

import json
from pathlib import Path

import pytest
from soren_diagnosis_engine.llm.client import GuardedLLM
from soren_diagnosis_engine.llm.fake import FakeProvider
from soren_diagnosis_engine.llm.resilience import CircuitBreaker, RetryPolicy
from soren_evaluation.dataset import dump, load
from soren_evaluation.harness import run, run_case
from soren_evaluation.metrics import summarize
from soren_evaluation.report import render
from soren_evaluation.synthetic import generate

DATASET = (
    Path(__file__).resolve().parents[3] / "tests" / "evaluation" / "datasets" / "synthetic-v1.jsonl"
)


def test_dataset_v1_tem_120_casos_com_15_sem_causa_e_e_reproduzivel(tmp_path: Path) -> None:
    cases = generate()
    assert len(cases) >= 120
    assert sum(1 for case in cases if case.label and case.label.expected_inconclusive) >= 15
    assert {case.source.rule for case in cases} >= {f"INT-00{n}" for n in range(1, 9)}
    out = tmp_path / "v1.jsonl"
    dump(cases, out)
    assert load(out) == cases
    # O sintético versionado é o que o gerador produz; os casos reais ficam em outro arquivo.
    assert load(DATASET) == generate()


@pytest.mark.asyncio
async def test_rules_only_classifica_e_respeita_o_inconclusivo() -> None:
    results = await run(generate(), "rules_only")
    metrics = summarize("rules_only", results)
    assert metrics.category_accuracy >= 0.85
    assert metrics.inconclusive_rate == 1.0
    assert metrics.false_inconclusive == 0
    assert metrics.hallucination_rate is None
    assert sum(metrics.confusion["AUTH"].values()) == 17


@pytest.mark.asyncio
async def test_hibrido_mede_alucinacao_juiz_tokens_e_custo() -> None:
    [case] = [c for c in generate() if c.id == "syn-timeout-00"]
    error = next(e for e in case.events if e.error)
    answer = {
        "classification": "TIMEOUT",
        "status": "IDENTIFIED",
        "probable_cause": "O SAP demorou além do timeout.",
        "confidence": 0.7,
        "responsible_system": case.integration.target_system,
        "evidence": [
            {"ref": error.id, "finding": "erro"},
            {"ref": "evt-inventado", "finding": "não existe"},
        ],
        "hypotheses": [],
        "recommendations": [],
        "requires_human_review": True,
    }
    provider = FakeProvider([json.dumps(answer)])
    llm = GuardedLLM(
        provider, breaker=CircuitBreaker(), policy=RetryPolicy(attempts=1, base_seconds=0)
    )
    judged: list[tuple[str, str]] = []

    async def judge(expected: str, proposed: str) -> bool:
        judged.append((expected, proposed))
        return True

    result = await run_case(case, "hybrid", llm, judge)
    assert result.predicted_category == "TIMEOUT"
    assert (result.discarded_evidence, result.cited_evidence) == (1, 2)
    assert result.cause_correct is True
    assert judged[0][1] == "O SAP demorou além do timeout."
    metrics = summarize(
        "hybrid", [result], {"fake-reasoning": {"input_per_mtok": 1.0, "output_per_mtok": 2.0}}
    )
    assert metrics.hallucination_rate == 0.5
    assert metrics.cause_accuracy == 1.0
    assert metrics.input_tokens > 0
    assert metrics.cost_usd is not None


@pytest.mark.asyncio
async def test_relatorio_tem_as_metricas_e_avisa_que_so_ha_sinteticos() -> None:
    cases = generate()
    metrics = summarize("rules_only", await run(cases, "rules_only"))
    text = render(cases, [metrics], "v1.jsonl", [])
    assert "| rules_only | 100,0%" in text
    assert "Matriz de confusão · rules_only" in text
    assert "Só casos sintéticos" in text
    assert "heurística (não calibrada)" in text


@pytest.mark.asyncio
async def test_falha_do_llm_no_hibrido_nao_conta_como_acerto_e_juiz_fora_nao_derruba() -> None:
    from soren_diagnosis_engine.llm.base import LLMUnavailableError

    [case] = [c for c in generate() if c.id == "syn-auth-00"]
    provider = FakeProvider([LLMUnavailableError("fora")])
    llm = GuardedLLM(
        provider, breaker=CircuitBreaker(), policy=RetryPolicy(attempts=1, base_seconds=0)
    )

    async def judge(expected: str, proposed: str) -> bool:
        raise LLMUnavailableError("juiz fora")

    result = await run_case(case, "hybrid", llm, judge)
    assert result.llm_failed is True
    assert result.predicted_category is None
    assert result.cited_evidence == 0
    metrics = summarize("hybrid", [result])
    assert (metrics.llm_failures, metrics.category_accuracy) == (1, 0.0)


@pytest.mark.asyncio
async def test_classificacao_fora_das_categorias_conta_como_erro_no_hibrido() -> None:
    [case] = [c for c in generate() if c.id == "syn-timeout-00"]
    error = next(e for e in case.events if e.error)
    answer = {
        "classification": "UPSTREAM_TIMEOUT",
        "status": "IDENTIFIED",
        "probable_cause": "Timeout.",
        "confidence": 0.7,
        "responsible_system": "indeterminado",
        "evidence": [{"ref": error.id, "finding": "erro"}],
        "hypotheses": [],
        "recommendations": [],
        "requires_human_review": True,
    }
    provider = FakeProvider([json.dumps(answer)])
    llm = GuardedLLM(
        provider, breaker=CircuitBreaker(), policy=RetryPolicy(attempts=1, base_seconds=0)
    )
    result = await run_case(case, "hybrid", llm)
    assert result.predicted_category is None


def test_compara_perfis_com_diferenca_de_qualidade_e_custo() -> None:
    from soren_evaluation.compare import render as render_profiles

    standard = {
        "hybrid": {
            "cases": 100,
            "category_accuracy": 0.90,
            "cause_accuracy": 0.80,
            "inconclusive_rate": 0.95,
            "hallucination_rate": 0.01,
            "cost_usd": 2.0,
            "latency_p95_ms": 9000.0,
        }
    }
    brazil = {
        "hybrid": {
            **standard["hybrid"],
            "category_accuracy": 0.87,
            "cost_usd": 1.2,
            "latency_p95_ms": 7200.0,
        }
    }
    report = render_profiles({"standard": standard, "br_region": brazil})
    assert "| Precisão de categoria | 90,0% | 87,0% (-3,0 p.p.) |" in report
    assert "| Custo por Diagnóstico | US$ 0,0200 | US$ 0,0120 (-40%) |" in report
    assert "7200 ms (-20%)" in report


def test_recomendacao_pelo_criterio_de_custo_e_precisao() -> None:
    from soren_evaluation.compare import recommend

    base = {
        "cases": 100,
        "category_accuracy": 0.90,
        "cause_accuracy": 0.80,
        "cost_usd": 2.0,
        "llm_failures": 1,
        "judge": "anthropic",
    }
    cheaper = {**base, "category_accuracy": 0.89, "cost_usd": 1.2}
    assert recommend(base, cheaper).startswith("adotar")
    # Exatamente 2 p.p. e exatamente 30% ainda passam (sem o erro de ponto flutuante).
    edge = {**base, "category_accuracy": 0.88, "cost_usd": 1.4}
    assert recommend(base, edge).startswith("adotar")
    worse = {**base, "cause_accuracy": 0.77, "cost_usd": 1.0}
    assert recommend(base, worse).startswith("não adotar: perda acima de 2 p.p.")
    small_saving = {**base, "cost_usd": 1.8}
    assert recommend(base, small_saving).startswith("não adotar: economia abaixo de 30%")
    flaky = {**base, "cost_usd": 1.0, "llm_failures": 35}
    assert recommend(base, flaky).startswith("não adotar: mais falhas do LLM")
    assert "prices.json" in recommend(base, {**base, "cost_usd": None})
    assert "Causa provável" in recommend(base, {**base, "cause_accuracy": None})
    assert "juízes diferentes" in recommend(base, {**base, "judge": "vertex"})
    assert "datasets diferentes" in recommend(base, {**base, "cases": 10})
