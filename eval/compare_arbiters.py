"""Compare the rule-based arbiter with the LLM arbiter on the same cases.

Usage:  .venv/bin/python -m eval.compare_arbiters [--limit N]
Needs a running Ollama server with the model in VERICLAIM_LLM_MODEL.

Writes results/arbiter-comparison.json and results/arbiter-comparison.md.
"""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from collections import Counter
from pathlib import Path

from vericlaim import llm_arbiter, orchestrator, perturb
from vericlaim.models import StageStatus

from .run_eval import RESULTS, p95, pct


def correct(case: perturb.Case, decision: str | None, route: str | None, cited: list[str]) -> bool:
    return (decision, route) == (case.expected_decision, case.expected_route) and set(case.required_citations) <= set(cited)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="only the first N cases (0 = all)")
    args = parser.parse_args()
    if not llm_arbiter.is_available():
        raise SystemExit(f"Ollama is not running or model {llm_arbiter.MODEL} is missing at {llm_arbiter.OLLAMA_HOST}")

    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        cases = perturb.dev_cases() + perturb.build(Path(tmp))
        if args.limit:
            cases = cases[: args.limit]
        for i, case in enumerate(cases, 1):
            t0 = time.perf_counter()
            rules = orchestrator.run(case.claim, case.policy, arbiter_mode="rules").decision
            t_rules = (time.perf_counter() - t0) * 1000
            t0 = time.perf_counter()
            llm = orchestrator.run(case.claim, case.policy, arbiter_mode="llm").decision
            t_llm = (time.perf_counter() - t0) * 1000
            first = llm.llm_trace[0] if llm.llm_trace else {}
            row = {
                "case_id": case.case_id,
                "description": case.description,
                "expected": f"{case.expected_decision} / {case.expected_route}",
                "rules": {"decision": rules.decision, "route": rules.route, "ok": correct(case, rules.decision, rules.route, rules.citations),
                          "invalid_citation": rules.status == StageStatus.citation_invalid, "latency_ms": round(t_rules, 1)},
                "llm": {"decision": llm.decision, "route": llm.route, "arbiter": llm.arbiter, "attempts": llm.attempts,
                        "ok": correct(case, llm.decision, llm.route, llm.citations),
                        "invalid_citation": llm.status == StageStatus.citation_invalid,
                        "accepted_first_try": llm.arbiter.startswith("llm") and llm.attempts == 1,
                        "accepted_after_retry": llm.arbiter.startswith("llm") and llm.attempts > 1,
                        "fallback": not llm.arbiter.startswith("llm"),
                        "first_attempt": {"decision": first.get("decision"), "route": first.get("route"),
                                          "ok": correct(case, first.get("decision"), first.get("route"), first.get("citations", [])),
                                          "rejection_kinds": first.get("kinds", [])},
                        "trace": llm.llm_trace,
                        "explanation": llm.explanation,
                        "latency_ms": round(t_llm, 1)},
            }
            row["agree"] = (rules.decision, rules.route) == (llm.decision, llm.route)
            rows.append(row)
            print(f"[{i}/{len(cases)}] {case.case_id}: rules={'ok' if row['rules']['ok'] else 'MISS'} "
                  f"llm={llm.decision}/{llm.route} via {llm.arbiter} ({llm.attempts} att, {t_llm / 1000:.1f}s)", flush=True)

    n = len(rows)
    L = [r["llm"] for r in rows]
    kinds = Counter(k for r in L for t in r["trace"] for k in t.get("kinds", []))
    summary = {
        "model": llm_arbiter.MODEL,
        "n_cases": n,
        "rules": {
            "final_accuracy_pct": pct(sum(r["rules"]["ok"] for r in rows), n),
            "invalid_citation_pct": pct(sum(r["rules"]["invalid_citation"] for r in rows), n),
            "latency_ms_mean": round(statistics.mean(r["rules"]["latency_ms"] for r in rows), 1),
        },
        "llm": {
            "raw_first_attempt_accuracy_pct": pct(sum(x["first_attempt"]["ok"] for x in L), n),
            "accepted_first_try_pct": pct(sum(x["accepted_first_try"] for x in L), n),
            "accepted_after_retry_pct": pct(sum(x["accepted_after_retry"] for x in L), n),
            "fallback_to_rules_pct": pct(sum(x["fallback"] for x in L), n),
            "final_accuracy_pct": pct(sum(x["ok"] for x in L), n),
            "final_invalid_citation_pct": pct(sum(x["invalid_citation"] for x in L), n),
            "rejected_answers_by_kind": dict(kinds),
            "latency_s_mean": round(statistics.mean(x["latency_ms"] for x in L) / 1000, 1),
            "latency_s_p95": round(p95([x["latency_ms"] for x in L]) / 1000, 1),
        },
        "agreement_rules_vs_llm_pct": pct(sum(r["agree"] for r in rows), n),
        "cost_eur_per_claim": 0.0,
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "arbiter-comparison.json").write_text(json.dumps({"summary": summary, "cases": rows}, indent=2), encoding="utf-8")

    s, l = summary["rules"], summary["llm"]
    md = [
        "# Rule-based arbiter vs LLM arbiter",
        "",
        f"Model: `{summary['model']}` via Ollama, local, temperature 0. {n} cases (4 dev + perturbations). Cost: 0 EUR.",
        "",
        "The LLM receives only the EvidenceStore and retrieved clauses. Each answer is checked by the citation",
        "validator and the contract guardrails; a rejected answer is retried once with the errors, then the",
        "rule-based arbiter decides (fallback).",
        "",
        "| Metric | Rules | LLM |",
        "| --- | ---: | ---: |",
        f"| Final accuracy (decision + route + required clauses) | {s['final_accuracy_pct']} % | {l['final_accuracy_pct']} % |",
        f"| Raw first-attempt accuracy (before any check) | - | {l['raw_first_attempt_accuracy_pct']} % |",
        f"| Accepted on first try | - | {l['accepted_first_try_pct']} % |",
        f"| Accepted after one retry | - | {l['accepted_after_retry_pct']} % |",
        f"| Fell back to rules | - | {l['fallback_to_rules_pct']} % |",
        f"| Final decisions with invalid citation | {s['invalid_citation_pct']} % | {l['final_invalid_citation_pct']} % |",
        f"| Mean latency per claim | {s['latency_ms_mean']} ms | {l['latency_s_mean']} s (p95 {l['latency_s_p95']} s) |",
        "",
        f"Rejected LLM answers by reason: {l['rejected_answers_by_kind']}. "
        f"Agreement rules vs final LLM path: {summary['agreement_rules_vs_llm_pct']} %.",
        "",
        "| Case | Expected | Rules | LLM first attempt | LLM final (path) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        fa = r["llm"]["first_attempt"]
        md.append(f"| {r['case_id']} {r['description']} | {r['expected']} | "
                  f"{r['rules']['decision']} / {r['rules']['route']} {'ok' if r['rules']['ok'] else '**miss**'} | "
                  f"{fa['decision']} / {fa['route']} {'ok' if fa['ok'] else '**miss**'} | "
                  f"{r['llm']['decision']} / {r['llm']['route']} ({r['llm']['arbiter']}, {r['llm']['attempts']} att) |")
    (RESULTS / "arbiter-comparison.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
