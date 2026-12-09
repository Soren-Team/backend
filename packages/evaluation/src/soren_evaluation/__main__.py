"""CLI da avaliação (ticket #30).

python -m soren_evaluation generate            dataset sintético v1
python -m soren_evaluation run --modes rules_only hybrid --provider anthropic --judge
python -m soren_evaluation gate                gate de regressão (rules_only, 2 p.p.)
python -m soren_evaluation label ARQUIVO       rotulagem por especialista, caso a caso
python -m soren_evaluation sample RESULTADOS   amostra de 20% do juiz para conferência humana
python -m soren_evaluation run --modes hybrid --profile br_region --json reports/br_region.json
python -m soren_evaluation compare standard=reports/standard.json br_region=reports/br_region.json
                                             diferença de qualidade e custo entre perfis (#45)
"""

import argparse
import asyncio
import json
import random
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any, cast, get_args

from soren_diagnosis_engine.diagnosis.engine import Routing

from soren_evaluation.dataset import Case, Label, dump, load
from soren_evaluation.harness import CATEGORIES, CaseResult, Judge, run
from soren_evaluation.metrics import Metrics, summarize, write_json
from soren_evaluation.report import render
from soren_evaluation.synthetic import generate

ROOT = Path(__file__).resolve().parents[4] / "tests" / "evaluation"
DATASETS = ROOT / "datasets"
# O sintético sai do gerador e é sobrescrito por ele; os casos reais ficam num arquivo próprio
# (`real-v1.jsonl`), que o gerador nunca toca.
SYNTHETIC = DATASETS / "synthetic-v1.jsonl"
REAL = DATASETS / "real-v1.jsonl"
BASELINE = ROOT / "baseline.json"
PRICES = ROOT / "prices.json"
TOLERANCE = 0.02


def guarded(provider: str, local: tuple[str, str] | None = None) -> Any:
    """`local`: (URL, modelo) do servidor open-weights, quando `provider` é `local`."""
    from soren_diagnosis_engine.llm.client import GuardedLLM
    from soren_diagnosis_engine.llm.registry import provider_for
    from soren_diagnosis_engine.llm.resilience import RetryPolicy

    if provider == "local":
        # Modelos open-weights (8 a 70B, #47) num servidor compatível com a API da OpenAI, com
        # uma tentativa e o prazo longo (como o worker): repetir manda o prompt de novo a um
        # servidor que atende um por vez.
        from soren_diagnosis_engine.llm.local import LocalProvider, PrivateEndpoint

        if not local or not all(local):
            raise SystemExit("o provedor local precisa de --local-url e --local-model")
        model = LocalProvider(PrivateEndpoint(local[0], LOCAL_TIMEOUT), local[1], LOCAL_TIMEOUT)
        policy = RetryPolicy(attempts=1, timeout_seconds=LOCAL_TIMEOUT + 15)
        return lambda: GuardedLLM(model, policy=policy)
    chosen = provider_for(provider)
    return lambda: GuardedLLM(chosen)


LOCAL_TIMEOUT = 300.0


def dataset(paths: list[str] | None) -> list[Case]:
    files = [Path(p) for p in paths] if paths else sorted(DATASETS.glob("*.jsonl"))
    return [case for path in files for case in load(path)]


async def evaluate(
    cases: list[Case],
    modes: list[str],
    provider: str | None,
    judge: bool,
    judge_provider: str | None = None,
    routing: str = "fixed",
    local: tuple[str, str] | None = None,
) -> tuple[list[Metrics], list[CaseResult]]:
    """`judge_provider`: o mesmo juiz em todos os perfis (#45), para a diferença de qualidade
    ser do modelo avaliado e não do juiz; sem ele, o juiz é o próprio provedor."""
    llm = guarded(provider, local) if provider else None
    referee: Judge | None = None
    if judge and provider:
        from soren_evaluation.judge import LLMJudge

        referee = LLMJudge(guarded(judge_provider or provider, local)())
    prices = json.loads(PRICES.read_text(encoding="utf-8")) if PRICES.exists() else None
    metrics, everything = [], []
    for mode in modes:
        if mode == "hybrid" and llm is None:
            raise SystemExit("o modo hybrid precisa de --provider (anthropic ou vertex)")
        # O juiz só no híbrido: no rules_only a Causa é o texto fixo da Regra.
        results = await run(
            cases,
            cast("Any", mode),
            llm if mode == "hybrid" else None,
            referee if mode == "hybrid" else None,
            cast("Any", routing),
        )
        metrics.append(summarize(mode, results, prices))
        everything += results
    return metrics, everything


def command_compare(args: argparse.Namespace) -> None:
    from soren_evaluation.compare import load
    from soren_evaluation.compare import render as render_profiles

    out = Path(args.out or ROOT / "reports" / f"perfis-{date.today().isoformat()}.md")
    out.write_text(render_profiles(load(args.reports)), encoding="utf-8")
    print(f"comparação: {out}")


def command_run(args: argparse.Namespace) -> None:
    if args.profile:
        from soren_diagnosis_engine.llm.registry import PROFILES

        args.provider = PROFILES[args.profile]
        if args.judge and not args.judge_provider:
            raise SystemExit("com --profile e --judge, fixe o juiz: --judge-provider anthropic")
    cases = dataset(args.dataset)
    cases = cases[: args.limit] if args.limit else cases
    metrics, results = asyncio.run(
        evaluate(cases, args.modes, args.provider, args.judge, args.judge_provider, args.routing)
    )
    notes = []
    if "hybrid" not in args.modes:
        notes.append(
            "Modo hybrid não rodado aqui: precisa do provedor real (job semanal do CI,"
            " `make eval-hybrid`)."
        )
    if not args.judge:
        notes.append("Causa provável sem juiz LLM nesta rodada (use --judge com --provider).")
    if not PRICES.exists():
        notes.append("Custo em aberto: preencha tests/evaluation/prices.json com a tabela oficial.")
    report = Path(args.report_dir) / f"{date.today().isoformat()}.md"
    names = ", ".join(args.dataset) if args.dataset else "datasets/*.jsonl"
    report.write_text(render(cases, metrics, names, notes), encoding="utf-8")
    write_json(metrics, Path(args.json))
    # O juiz vai junto: o `compare` só recomenda entre variantes com o mesmo juiz.
    written = json.loads(Path(args.json).read_text(encoding="utf-8"))
    for found in written.values():
        found["judge"] = (args.judge_provider or args.provider) if args.judge else None
    Path(args.json).write_text(
        json.dumps(written, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    Path(args.results).write_text(
        "\n".join(json.dumps(asdict(r), ensure_ascii=False) for r in results) + "\n",
        encoding="utf-8",
    )
    print(f"relatório: {report}")


GATED = ("category_accuracy", "inconclusive_rate")


def command_gate(args: argparse.Namespace) -> None:
    """Falha se a precisão de categoria ou o inconclusivo correto do rules_only cair mais de 2 p.p.
    contra a linha de base (um caso sem causa que passa a ganhar categoria também reprova)."""
    cases = dataset(args.dataset)
    [metrics], _ = asyncio.run(evaluate(cases, ["rules_only"], None, False))
    current = {name: getattr(metrics, name) or 0.0 for name in GATED}
    if args.update:
        BASELINE.write_text(json.dumps({"rules_only": current}, indent=2) + "\n", encoding="utf-8")
        print(f"linha de base: {current}")
        return
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))["rules_only"]
    failed = False
    for name in GATED:
        print(f"{name}: {current[name]:.4f} (linha de base {baseline[name]:.4f})")
        if current[name] < baseline[name] - TOLERANCE:
            print(f"regressão acima de 2 p.p. em {name}")
            failed = True
    if failed:
        sys.exit(1)


def command_generate(args: argparse.Namespace) -> None:
    cases = generate(args.seed)
    dump(cases, Path(args.out))
    print(f"{len(cases)} casos em {args.out}")


YES = {"s", "sim", "y", "yes"}
SYSTEMS = ("sap", "salesforce", "gcp", "other")


def ask(prompt: str, default: str | None, choices: tuple[str, ...] | None = None) -> str:
    """Repete a pergunta até ter uma resposta válida (Enter usa o valor atual, se houver)."""
    while True:
        answer = input(f"{prompt} [{default or ''}]: ").strip() or (default or "")
        if choices is not None:
            answer = answer.upper() if choices == CATEGORIES else answer.lower()
            if answer in choices:
                return answer
            print(f"  use uma destas: {', '.join(choices)}")
            continue
        if answer:
            return answer
        print("  resposta obrigatória")


def command_label(args: argparse.Namespace) -> None:
    """Rotulagem por especialista: mostra os Eventos e pergunta o gabarito; Enter mantém."""
    path = Path(args.dataset)
    cases = load(path)
    for case in cases:
        if case.label is not None and not args.review:
            continue
        print(f"\n== {case.id} · {case.integration.name} ({case.source.kind})")
        for event in case.events:
            error = event.error or ""
            print(f"  {event.timestamp:%H:%M:%S} {event.severity:8} {event.operation} {error}")
        current = case.label
        default = "s" if current and current.expected_inconclusive else "n"
        no_cause = input(f"Sem causa identificável? (s/n) [{default}]: ").strip().lower() or default
        if no_cause in YES:
            case.label = Label(
                category=None,
                probable_cause=None,
                responsible_system=None,
                expected_inconclusive=True,
                labeled_by=args.who,
            )
        else:
            case.label = Label(
                category=ask("Categoria", current.category if current else None, CATEGORIES),
                probable_cause=ask("Causa provável", current.probable_cause if current else None),
                responsible_system=cast(
                    "Any",
                    ask(
                        "Sistema responsável",
                        current.responsible_system if current else None,
                        SYSTEMS,
                    ),
                ),
                expected_inconclusive=False,
                labeled_by=args.who,
            )
        dump(cases, path)


def command_sample(args: argparse.Namespace) -> None:
    """20% dos casos julgados, para uma pessoa conferir o veredito do juiz (CSV)."""
    rows = [
        json.loads(line)
        for line in Path(args.results).read_text(encoding="utf-8").splitlines()
        if line
    ]
    judged = [row for row in rows if row["cause_correct"] is not None]
    rng = random.Random(args.seed)  # noqa: S311 - amostragem, não segredo
    chosen = rng.sample(judged, max(1, round(len(judged) * 0.2))) if judged else []
    print("case_id,mode,juiz,gabarito,proposta,humano")
    for row in chosen:
        fields = [
            row["case_id"],
            row["mode"],
            str(row["cause_correct"]),
            row["expected_cause"] or "",
            row["probable_cause"] or "",
        ]
        print(",".join('"' + value.replace('"', "'") + '"' for value in fields) + ",")


def main() -> None:
    parser = argparse.ArgumentParser(prog="soren_evaluation")
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("generate")
    gen.add_argument("--seed", type=int, default=30)
    gen.add_argument("--out", default=str(SYNTHETIC))
    runner = commands.add_parser("run")
    runner.add_argument("--dataset", nargs="+", help="padrão: todos os datasets/*.jsonl")
    runner.add_argument(
        "--modes", nargs="+", default=["rules_only"], choices=["rules_only", "hybrid"]
    )
    runner.add_argument("--provider", choices=["anthropic", "vertex", "vertex_dedicated", "local"])
    # #47: modelo menor em todas as etapas (`fast`) ou só nos casos simples (`by_complexity`).
    runner.add_argument("--routing", choices=list(get_args(Routing)), default="fixed")
    runner.add_argument("--local-url", help="servidor compatível com a API da OpenAI (/v1)")
    runner.add_argument("--local-model", help="modelo servido (ex.: llama-3.1-70b-instruct)")
    # Perfil de IA (ADR-0018): escolhe o provedor dele.
    runner.add_argument("--profile", choices=["standard", "br_region", "dedicated"])
    # Juiz fixo entre perfis: compare só faz sentido com o mesmo juiz.
    runner.add_argument("--judge-provider", choices=["anthropic", "vertex"])
    runner.add_argument("--judge", action="store_true")
    runner.add_argument("--limit", type=int)
    runner.add_argument("--report-dir", default=str(ROOT / "reports"))
    runner.add_argument("--json", default=str(ROOT / "reports" / "latest.json"))
    runner.add_argument("--results", default=str(ROOT / "reports" / "latest-results.jsonl"))
    gate = commands.add_parser("gate")
    gate.add_argument("--dataset", nargs="+", help="padrão: todos os datasets/*.jsonl")
    gate.add_argument("--update", action="store_true")
    label = commands.add_parser("label")
    label.add_argument("dataset")
    label.add_argument("--who", required=True)
    label.add_argument("--review", action="store_true")
    sample = commands.add_parser("sample")
    sample.add_argument("results")
    sample.add_argument("--seed", type=int, default=30)
    compare = commands.add_parser("compare")
    compare.add_argument(
        "reports", nargs="+", help="perfil=arquivo.json (o primeiro é a referência)"
    )
    compare.add_argument("--out", help="padrão: reports/perfis-<data>.md")
    args = parser.parse_args()
    {
        "generate": command_generate,
        "run": command_run,
        "gate": command_gate,
        "label": command_label,
        "sample": command_sample,
        "compare": command_compare,
    }[args.command](args)


if __name__ == "__main__":
    main()
