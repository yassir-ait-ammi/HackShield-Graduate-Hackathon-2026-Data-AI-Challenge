"""Evaluation bench: dev cases + held-out perturbations.

Usage:  .venv/bin/python -m eval.run_eval [--repeat 20]

Writes results/metrics.json, results/eval-report.md,
results/example-decision.json and results/decisions/*.json.
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from vericlaim import arbiter, citations, contract, loader, orchestrator, perturb
from vericlaim.models import ReasoningStep, StageStatus

RESULTS = loader.ROOT / "results"
UNUSABLE = {StageStatus.invalid_input, StageStatus.low_quality, StageStatus.extraction_failed}


def pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def p95(values: list[float]) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]


def prf(tp: int, fp: int, fn: int) -> dict:
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = (2 * precision * recall / (precision + recall)) if precision and recall else None
    r = lambda x: round(x, 3) if x is not None else None  # noqa: E731
    return {"precision": r(precision), "recall": r(recall), "f1": r(f1)}


def evaluate_split(cases: list[perturb.Case], repeat: int) -> tuple[dict, list[dict]]:
    rows = []
    stage_runs: Counter = Counter()
    stage_fail: Counter = Counter()
    latencies: list[float] = []
    for case in cases:
        runs = [orchestrator.run(case.claim, case.policy) for _ in range(repeat)]
        result = runs[0]
        latencies += [r.latency_ms for r in runs]
        for s in result.stages:
            stage_runs[s.stage] += 1
            if s.status in UNUSABLE:
                stage_fail[s.stage] += 1
        d = result.decision
        retrieved = {c.clause_id for c in result.retrieved_clauses}
        rows.append(
            {
                "case_id": case.case_id,
                "description": case.description,
                "tags": case.tags,
                "expected": {"decision": case.expected_decision, "route": case.expected_route,
                             "citations": case.required_citations},
                "got": {"decision": d.decision, "route": d.route, "fraud_score": d.fraud_score,
                        "fraud_risk": d.fraud_risk, "citations": d.citations,
                        "eligible_amount_eur": d.eligible_amount_eur, "confidence": d.confidence},
                "decision_ok": d.decision == case.expected_decision,
                "route_ok": d.route == case.expected_route,
                "citations_ok": set(case.required_citations) <= set(d.citations),
                "retrieval_ok": set(case.required_citations) <= retrieved,
                "citation_invalid": d.status == StageStatus.citation_invalid,
                "fraud_label": case.fraud_label,
                "fraud_pred": d.route == "fraud_review",
                "latency_ms": statistics.mean(r.latency_ms for r in runs),
                "result": result,
            }
        )

    n = len(rows)
    tp = sum(r["fraud_label"] and r["fraud_pred"] for r in rows)
    fp = sum(not r["fraud_label"] and r["fraud_pred"] for r in rows)
    fn = sum(r["fraud_label"] and not r["fraud_pred"] for r in rows)
    tn = n - tp - fp - fn
    auto_pred = [r for r in rows if r["got"]["route"] == "automatic"]
    review_pred = [r for r in rows if r["got"]["route"] != "automatic"]
    review_true = [r for r in rows if r["expected"]["route"] != "automatic"]

    metrics = {
        "n_cases": n,
        "decision_accuracy_pct": pct(sum(r["decision_ok"] for r in rows), n),
        "route_accuracy_pct": pct(sum(r["route_ok"] for r in rows), n),
        "end_to_end_exact_pct": pct(sum(r["decision_ok"] and r["route_ok"] and r["citations_ok"] for r in rows), n),
        "required_citations_present_pct": pct(sum(r["citations_ok"] for r in rows), n),
        "rag_required_clause_recall_pct": pct(sum(r["retrieval_ok"] for r in rows), n),
        "decisions_with_invalid_citation_pct": pct(sum(r["citation_invalid"] for r in rows), n),
        "human_or_fraud_review_rate_pct": pct(len(review_pred), n),
        "automatic_route_precision_pct": pct(sum(r["route_ok"] for r in auto_pred), len(auto_pred)),
        "review_route_precision_pct": pct(sum(r["expected"]["route"] != "automatic" for r in review_pred), len(review_pred)),
        "review_route_recall_pct": pct(sum(r["got"]["route"] != "automatic" for r in review_true), len(review_true)),
        "fraud_review": {"confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn}, **prf(tp, fp, fn)},
        "fraud_scores": {r["case_id"]: r["got"]["fraud_score"] for r in rows},
        "latency_ms": {"mean": round(statistics.mean(latencies), 2), "p95": round(p95(latencies), 2),
                       "runs": len(latencies)},
        "stage_failure_rate_pct": {s: pct(stage_fail[s], stage_runs[s]) for s in sorted(stage_runs)},
    }
    return metrics, rows


def extraction_accuracy() -> dict:
    """Compare extracted values with data/sample-claim/expected-evidence-store.json."""
    expected = json.loads((loader.DATA / "sample-claim" / "expected-evidence-store.json").read_text())
    claim, policy = loader.load_sample_claim()
    store = orchestrator.run(claim, policy).evidence_store
    exp = {e["evidence_id"]: e for e in expected["evidences"]}
    date_ev = store.get("ev-form-incident-date")
    checks = {
        "incident_date": (exp["ev-form-incident-date"]["attributes"]["incident_date"],
                          date_ev.attributes.get("incident_date") if date_ev else None),
        "estimate_amount": (exp["ev-pdf-estimate-amount"]["attributes"]["amount_eur"],
                            next((e.attributes["amount_eur"] for e in store.by_attr(field="estimate_amount")), None)),
    }
    for exp_id, img in [("ev-image-left-side-damage", "ev-image-damage-left-side"),
                        ("ev-image-front-bumper-clear", "ev-image-damage-front-bumper"),
                        ("ev-image-rear-view-clear", "ev-image-damage-rear-view")]:
        got = store.get(img)
        checks[f"{img}.zone"] = (exp[exp_id]["attributes"]["zone"], got.attributes.get("zone") if got else None)
        checks[f"{img}.severity"] = (exp[exp_id]["attributes"]["severity"], got.attributes.get("severity") if got else None)
    detail = {k: {"expected": e, "got": g, "match": e == g} for k, (e, g) in checks.items()}
    return {"exact_match_pct": pct(sum(v["match"] for v in detail.values()), len(detail)), "fields": detail}


def blind_arbiter_check(cases: list[perturb.Case]) -> dict:
    """Run specialists, delete every raw file, then re-run the arbiter on the store alone."""
    same = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for case in cases:
            work = tmp / case.case_id
            work.mkdir()
            claim = case.claim.model_copy(deep=True)
            for att in claim.attachments:
                src = case.claim.resolve(att)
                if src.is_file():
                    shutil.copy(src, work / Path(att.path).name)
                att.path = Path(att.path).name
            claim.base_dir = str(work)
            first = orchestrator.run(claim, case.policy)
            shutil.rmtree(work)  # raw files are gone
            again = arbiter.decide(first.evidence_store, first.retrieved_clauses)
            again = citations.enforce(again, first.evidence_store, first.retrieved_clauses, contract.load_index())
            same += (again.decision, again.route, again.citations) == (
                first.decision.decision, first.decision.route, first.decision.citations)
    return {"cases": len(cases), "identical_without_raw_files": same}


def citation_injection_check(cases: list[perturb.Case]) -> dict:
    """Tamper with valid decisions (fake evidence id / fake clause) and count rejections."""
    index = contract.load_index()
    rejected = total = 0
    for case in cases:
        r = orchestrator.run(case.claim, case.policy)
        for fake in ("ev-invented-proof", "C-99"):
            d = r.decision.model_copy(deep=True)
            d.reasoning.append(ReasoningStep(statement="Affirmation inventee.", citations=[fake]))
            d.citations = sorted(set(d.citations) | {fake})
            out = citations.enforce(d, r.evidence_store, r.retrieved_clauses, index)
            total += 1
            rejected += out.status == StageStatus.citation_invalid
    return {"tampered_decisions": total, "rejected": rejected, "rejection_rate_pct": pct(rejected, total)}


def write_report(metrics: dict, rows_by_split: dict) -> str:
    lines = ["# VeriClaim - rapport d'evaluation", "",
             "Genere par `python -m eval.run_eval`. Pipeline deterministe, aucun appel LLM: cout marginal 0 EUR/dossier.", ""]
    for split, m in metrics["splits"].items():
        lines += [f"## Split `{split}` ({m['n_cases']} cas)", "", "| Metrique | Valeur |", "| --- | ---: |"]
        for k, v in m.items():
            if isinstance(v, (int, float)) or v is None:
                lines.append(f"| {k} | {v} |")
        fr = m["fraud_review"]
        lines += [f"| fraud_review precision / recall / F1 | {fr['precision']} / {fr['recall']} / {fr['f1']} |",
                  f"| fraud confusion (tp/fp/fn/tn) | {fr['confusion']['tp']}/{fr['confusion']['fp']}/{fr['confusion']['fn']}/{fr['confusion']['tn']} |",
                  f"| latence moyenne / p95 (ms) | {m['latency_ms']['mean']} / {m['latency_ms']['p95']} |", "",
                  "| Cas | Attendu | Obtenu | Score fraude | Citations | OK |", "| --- | --- | --- | ---: | --- | :---: |"]
        for r in rows_by_split[split]:
            ok = "oui" if r["decision_ok"] and r["route_ok"] and r["citations_ok"] else "**non**"
            clause_cites = [c for c in r["got"]["citations"] if c.startswith("C-")]
            lines.append(f"| {r['case_id']} {r['description']} | {r['expected']['decision']} / {r['expected']['route']} "
                         f"| {r['got']['decision']} / {r['got']['route']} | {r['got']['fraud_score']} "
                         f"| {', '.join(clause_cites)} | {ok} |")
        lines += ["", "Taux d'echec par etape (%): " + ", ".join(f"{k}={v}" for k, v in m["stage_failure_rate_pct"].items()), ""]
    lines += ["## Extraction (dossier `data/sample-claim`)", "",
              f"Exact match des champs: {metrics['extraction']['exact_match_pct']} %", "",
              "## Arbitre aveugle", "",
              f"{metrics['blind_arbiter']['identical_without_raw_files']}/{metrics['blind_arbiter']['cases']} decisions "
              "identiques apres suppression des pieces brutes.", "",
              "## Injection de citations", "",
              f"{metrics['citation_injection']['rejected']}/{metrics['citation_injection']['tampered_decisions']} "
              "decisions falsifiees rejetees.", ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=20, help="runs per case for latency")
    args = parser.parse_args()

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "decisions").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        dev = perturb.dev_cases()
        held_out = perturb.build(Path(tmp))
        dev_m, dev_rows = evaluate_split(dev, args.repeat)
        ho_m, ho_rows = evaluate_split(held_out, args.repeat)
        metrics = {
            "splits": {"dev": dev_m, "perturbations": ho_m},
            "extraction": extraction_accuracy(),
            "blind_arbiter": blind_arbiter_check(dev + held_out),
            "citation_injection": citation_injection_check(dev + held_out),
            "cost": {"llm_calls_per_claim": 0, "estimated_cost_eur_per_claim": 0.0,
                     "note": "Pipeline local deterministe; seul cout = CPU."},
        }
        rows_by_split = {"dev": dev_rows, "perturbations": ho_rows}
        for row in dev_rows + ho_rows:
            (RESULTS / "decisions" / f"{row['case_id']}.json").write_text(
                row["result"].model_dump_json(indent=2), encoding="utf-8")

    example = dev_rows[0]["result"].decision.model_dump(
        include={"claim_id", "decision", "route", "fraud_score", "fraud_signals", "eligible_amount_eur",
                 "citations", "confidence", "needs_human_review", "explanation"})
    (RESULTS / "example-decision.json").write_text(json.dumps(example, indent=2, ensure_ascii=False), encoding="utf-8")
    (RESULTS / "metrics.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    report = write_report(metrics, rows_by_split)
    (RESULTS / "eval-report.md").write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
