"""LLM arbiter: a local language model decides, the code verifies.

The model (Ollama, default llama3.2:3b) receives ONLY the validated
EvidenceStore and the clauses retrieved for this claim, never a file or a
path. It must answer with JSON that follows a fixed schema, and every
reasoning step must cite evidence ids or clause ids.

Division of labour:
- the LLM judges: decision, route, reasoning, explanation;
- the code computes: fraud score (from the audit) and the eligible amount
  (estimate - deductible), because arithmetic is not the model's job;
- the code verifies: citation validator + guardrails. A rejected answer is
  retried once with the errors fed back; if it fails again, or if the model
  is unavailable, the rule-based arbiter decides instead (fallback).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable

from . import arbiter as rules_arbiter
from . import citations, scope
from .audit import FRAUD_REVIEW_THRESHOLD, MATERIAL, risk_band
from .contract import ContractIndex
from .models import DecisionRecord, EvidenceStore, ReasoningStep, RetrievedClause, StageStatus

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
MODEL = os.environ.get("VERICLAIM_LLM_MODEL") or os.environ.get("LLM_MODEL") or "llama3.2:3b"
TIMEOUT_S = float(os.environ.get("VERICLAIM_LLM_TIMEOUT", "120"))
MAX_ATTEMPTS = 2

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        # Ordered checks, answered before the decision (helps small models).
        "check_1_excluded_or_out_of_scope": {"type": "boolean"},
        "check_2_evidence_missing_or_unusable": {"type": "boolean"},
        "check_3_material_contradiction": {"type": "boolean"},
        "decision": {"type": "string", "enum": ["covered", "not_covered", "undetermined"]},
        "route": {"type": "string", "enum": ["automatic", "human_review", "fraud_review"]},
        "reasoning": {
            "type": "array",
            "minItems": 1,
            "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {
                    "statement": {"type": "string"},
                    "citations": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                },
                "required": ["statement", "citations"],
            },
        },
        "explanation": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": [
        "check_1_excluded_or_out_of_scope",
        "check_2_evidence_missing_or_unusable",
        "check_3_material_contradiction",
        "decision", "route", "reasoning", "explanation", "confidence",
    ],
}

SYSTEM_PROMPT = """You are the claims arbiter of a fictitious motor insurer.
You see only structured evidence extracted by specialist agents and contract clauses, never the original files.

Answer the three checks IN ORDER, then decide. Stop at the first check that is true:
1. Excluded or out of scope? Read the evidence "ev-contract-scope": it states whether the incident type
   is covered and within the policy dates. Only if it says the claim is excluded or outside coverage/dates
   -> decision "not_covered", route "automatic". Cite ev-contract-scope and the clause it names.
2. Evidence missing or unusable (see MISSING EVIDENCE and UNUSABLE ATTACHMENTS)?
   -> decision "undetermined", route "human_review". Cite C-03. Missing evidence is not proof of fraud.
3. Material contradiction (see FRAUD SIGNALS marked "material")?
   -> decision "undetermined", route "fraud_review". Cite C-04. A signal is not proof: never accuse.
If all three are false: weak signals only -> "undetermined", "human_review", cite C-04;
no signal at all -> "covered", "automatic", cite C-01 and C-05.

Answer rules:
- At most 4 reasoning statements, each under 25 words, each citing ids copied exactly from the lists.
- Never invent an id. Never cite a clause that is not listed. Do not compute amounts.
- JSON only, in English."""


class LLMUnavailable(RuntimeError):
    pass


def build_prompt(store: EvidenceStore, clauses: list[RetrievedClause]) -> str:
    """Serialize the EvidenceStore and retrieved clauses. No file content, no paths."""
    evidence_lines = [f"- {e.evidence_id}: {e.claim}" for e in store.evidences]
    signal_lines = [
        f"- {s.code} ({'material' if s.code in MATERIAL else 'weak'}): {s.description} [{', '.join(s.evidence_ids)}]"
        for s in store.fraud.details
    ] or ["- none"]
    error_lines = [f"- {e.status.value}: {e.message}" for e in store.stage_errors] or ["- none"]
    clause_lines = [f"- {c.clause_id} ({c.title}): {c.text}" for c in clauses]
    return "\n".join(
        [
            f"CLAIM {store.claim_id}",
            "EVIDENCE:",
            *evidence_lines,
            f"MISSING EVIDENCE: {', '.join(store.consistency.missing_evidence) or 'none'}",
            "UNUSABLE ATTACHMENTS:",
            *error_lines,
            f"FRAUD SCORE: {store.fraud.score:.2f}",
            "FRAUD SIGNALS:",
            *signal_lines,
            "CONTRACT CLAUSES:",
            *clause_lines,
        ]
    )


# A client takes (system, user, schema) and returns the raw JSON text.
Client = Callable[[str, str, dict], str]


def ollama_client(system: str, user: str, schema: dict) -> str:
    body = json.dumps(
        {
            "model": MODEL,
            "stream": False,
            "format": schema,
            "options": {"temperature": 0, "seed": 42},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
    ).encode()
    req = urllib.request.Request(f"{OLLAMA_HOST}/api/chat", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            payload = json.loads(resp.read())
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise LLMUnavailable(f"Ollama unreachable at {OLLAMA_HOST}: {exc}") from exc
    if "error" in payload:
        raise LLMUnavailable(f"Ollama error: {payload['error']}")
    return payload["message"]["content"]


def is_available() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA_HOST}/api/tags", timeout=2) as resp:
            names = {m["name"] for m in json.loads(resp.read()).get("models", [])}
        return MODEL in names
    except Exception:
        return False


def scope_exclusion(store: EvidenceStore) -> str | None:
    """Clause that puts the claim out of scope, if any (deterministic facts only)."""
    result = scope.check(store)
    return result["clause"] if result and result["in_scope"] is False else None


def guardrail_errors(record: DecisionRecord, store: EvidenceStore) -> list[str]:
    """Contract-compliance checks the model cannot override.

    They come from the contract clauses and the facts in the EvidenceStore, not
    from the expected test answers. A violation triggers a retry with feedback.
    """
    decision, route, cited = record.decision, record.route, set(record.citations)
    errors = []
    if decision == "undetermined" and route == "automatic":
        errors.append("an undetermined decision cannot be routed automatically")
    if decision != "undetermined" and route != "automatic":
        errors.append(f"a '{decision}' decision must be routed 'automatic', got '{route}'")

    exclusion = scope_exclusion(store)
    missing = bool(store.consistency.missing_evidence or store.stage_errors)
    contradiction = bool(store.consistency.contradictions) or store.fraud.score >= FRAUD_REVIEW_THRESHOLD

    if exclusion:
        if decision != "not_covered":
            errors.append(f"check 1 is true: the claim is out of scope ({exclusion}), decision must be 'not_covered'")
        elif exclusion not in cited:
            errors.append(f"a not_covered decision must cite the clause that excludes it ({exclusion})")
        return errors
    if decision == "not_covered":
        errors.append("no exclusion, missing coverage or out-of-period fact supports 'not_covered'")
    if missing:
        if (decision, route) != ("undetermined", "human_review"):
            errors.append("check 2 is true: evidence is missing or unusable, answer must be undetermined / human_review")
        elif "C-03" not in cited:
            errors.append("a human review for missing evidence must cite C-03")
        return errors
    if contradiction:
        if (decision, route) != ("undetermined", "fraud_review"):
            errors.append("check 3 is true: material contradiction, answer must be undetermined / fraud_review")
        elif "C-04" not in cited:
            errors.append("a fraud review must cite C-04")
        return errors
    if route == "fraud_review":
        errors.append("fraud_review requires a material contradiction or a high fraud score; none exists")
    if decision == "covered":
        if store.consistency.status != "consistent":
            errors.append("cannot cover automatically while weak inconsistencies remain")
        if not store.by_attr(field="estimate_amount"):
            errors.append("cannot cover a claim without a repair estimate amount")
        if not {"C-01", "C-05"} <= cited:
            errors.append("a covered decision must cite C-01 (coverage) and C-05 (deductible)")
    return errors


def _eligible_amount(store: EvidenceStore) -> float | None:
    amounts = store.by_attr(field="estimate_amount")
    if not amounts:
        return None
    deductible = store.get("ev-policy-deductible")
    d = float(deductible.attributes["deductible_eur"]) if deductible else 0.0
    return max(0.0, float(amounts[0].attributes["amount_eur"]) - d)


def _to_record(raw: dict, store: EvidenceStore) -> DecisionRecord:
    steps = [
        ReasoningStep(statement=str(s.get("statement", "")), citations=[str(c).strip() for c in s.get("citations", [])])
        for s in raw.get("reasoning", [])
    ]
    decision, route = raw["decision"], raw["route"]
    amount = _eligible_amount(store) if decision == "covered" else (0.0 if decision == "not_covered" else None)
    return DecisionRecord(
        claim_id=store.claim_id,
        decision=decision,
        route=route,
        fraud_score=store.fraud.score,
        fraud_risk=risk_band(store.fraud.score, store.fraud.reliable),
        fraud_signals=[s.code for s in store.fraud.details],
        eligible_amount_eur=amount,
        citations=sorted({c for s in steps for c in s.citations}),
        confidence=round(min(max(float(raw.get("confidence", 0.5)), 0.0), 1.0), 2),
        needs_human_review=route != "automatic",
        explanation=str(raw.get("explanation", "")),
        reasoning=steps,
        status=StageStatus.ok if route == "automatic" else StageStatus.needs_human_review,
        arbiter=f"llm:{MODEL}",
    )


def decide(
    store: EvidenceStore,
    clauses: list[RetrievedClause],
    index: ContractIndex,
    client: Client | None = None,
) -> DecisionRecord:
    client = client or ollama_client
    user = build_prompt(store, clauses)
    notes: list[str] = []
    trace: list[dict] = []
    feedback = ""
    start = time.perf_counter()

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            text = client(SYSTEM_PROMPT, user + feedback, OUTPUT_SCHEMA)
        except LLMUnavailable as exc:
            notes.append(f"LLM unavailable: {exc}")
            trace.append({"attempt": attempt, "unavailable": True, "errors": [str(exc)]})
            break
        try:
            raw = json.loads(text)
            record = _to_record(raw, store)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            errors = [f"invalid JSON output: {exc}"]
            trace.append({"attempt": attempt, "decision": None, "route": None, "citations": [],
                          "errors": errors, "kinds": ["schema"]})
        else:
            g_errors = guardrail_errors(record, store)
            c_errors = citations.validate(record, store, clauses, index)
            errors = g_errors + c_errors
            trace.append({"attempt": attempt, "decision": record.decision, "route": record.route,
                          "citations": record.citations, "errors": errors,
                          "kinds": (["guardrail"] if g_errors else []) + (["citation"] if c_errors else [])})
            if not errors:
                record.attempts = attempt
                record.notes = notes + [f"LLM latency {1000 * (time.perf_counter() - start):.0f} ms"]
                record.llm_trace = trace
                return record
        notes.append(f"attempt {attempt} rejected: " + "; ".join(errors))
        feedback = (
            "\n\nYOUR PREVIOUS ANSWER WAS REJECTED for these reasons:\n- "
            + "\n- ".join(errors)
            + "\nFix them. Cite only ids from the lists above."
        )

    # Fallback: the deterministic arbiter decides, and the trace says why.
    fallback = citations.enforce(rules_arbiter.decide(store, clauses), store, clauses, index)
    fallback.arbiter = "rules (fallback from llm)"
    fallback.attempts = attempt
    fallback.llm_trace = trace
    fallback.notes = notes + [f"LLM time {1000 * (time.perf_counter() - start):.0f} ms before fallback"]
    return fallback
