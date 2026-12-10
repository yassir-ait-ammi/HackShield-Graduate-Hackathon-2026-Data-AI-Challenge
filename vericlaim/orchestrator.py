"""Deterministic orchestrator.

The coordinator is plain code: it fixes the steps, runs specialists in
parallel, turns every failure into an explicit state, and always runs to the
end. No language model chooses which checks run.

Flow: validation -> classification -> specialists (parallel) -> EvidenceStore
-> consistency/fraud audit -> contract retrieval -> blind arbiter ->
citation validator -> letter.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ValidationError

from . import arbiter, audit, citations, contract, letter, llm_arbiter
from .agents import document_agent, form_agent, image_agent, policy_agent
from .models import (
    ClaimInput,
    DecisionRecord,
    Evidence,
    EvidenceStore,
    Policy,
    RetrievedClause,
    StageReport,
    StageStatus,
)

SUPPORTED_TYPES = {"image", "pdf", "text"}
AUTO_INCIDENT_TYPES = {"collision", "theft", "glass", "mechanical_failure"}


class PipelineResult(BaseModel):
    claim_id: str
    stages: list[StageReport]
    evidence_store: EvidenceStore
    retrieved_clauses: list[RetrievedClause]
    decision: DecisionRecord
    letter: str
    latency_ms: float


def _timed(stage: str, fn: Callable, *args) -> tuple[list[Evidence], list[StageReport]]:
    start = time.perf_counter()
    try:
        evidences, reports = fn(*args)
    except Exception as exc:  # a crashing specialist becomes an observable state
        evidences, reports = [], [
            StageReport(stage=stage, status=StageStatus.extraction_failed, message=f"Internal error: {exc!r}")
        ]
    elapsed = (time.perf_counter() - start) * 1000
    for r in reports:
        r.latency_ms = round(elapsed / max(len(reports), 1), 3)
    return evidences, reports


def validate_input(claim: ClaimInput) -> tuple[list[tuple[str, Path, str]], list[StageReport]]:
    """Return routable attachments (type, path, name) and validation reports."""
    reports: list[StageReport] = []
    routable = []
    if not claim.attachments:
        reports.append(StageReport(stage="validation", status=StageStatus.invalid_input,
                                   message="No attachment provided."))
    for att in claim.attachments:
        path = claim.resolve(att)
        name = Path(att.path).name
        if att.type not in SUPPORTED_TYPES:
            reports.append(StageReport(stage="validation", status=StageStatus.invalid_input,
                                       message=f"Unsupported file type ({Path(att.path).suffix}).",
                                       source_ref=name))
        elif not path.is_file():
            reports.append(StageReport(stage="validation", status=StageStatus.invalid_input,
                                       message="Attachment not found.", source_ref=name))
        else:
            routable.append((att.type, path, name))
    if not reports:
        reports.append(StageReport(stage="validation", status=StageStatus.ok,
                                   message=f"{len(routable)} valid attachment(s)."))
    return routable, reports


def classify(claim: ClaimInput) -> StageReport:
    if claim.incident.type in AUTO_INCIDENT_TYPES:
        return StageReport(stage="classification", status=StageStatus.ok,
                           message=f"Domain 'auto', motor pipeline (type '{claim.incident.type}').")
    return StageReport(stage="classification", status=StageStatus.needs_human_review,
                       message=f"Type '{claim.incident.type}' is outside the known motor taxonomy.")


def run(
    claim: ClaimInput,
    policy: Policy | None,
    arbiter_mode: str = "rules",
    llm_client: llm_arbiter.Client | None = None,
) -> PipelineResult:
    """Run the full pipeline. arbiter_mode is "rules" (default) or "llm"."""
    t0 = time.perf_counter()
    stages: list[StageReport] = []

    def step(name: str, fn: Callable, *args):
        s = time.perf_counter()
        out = fn(*args)
        return out, round((time.perf_counter() - s) * 1000, 3)

    # 1. Validation and classification (deterministic) -----------------------
    (routable, v_reports), ms = step("validation", validate_input, claim)
    for r in v_reports:
        r.latency_ms = ms
    stages += v_reports
    stages.append(classify(claim))

    # 2. Specialists in parallel ---------------------------------------------
    jobs = [("form_agent", form_agent.run, claim), ("policy_agent", policy_agent.run, policy, claim.policy_id)]
    for kind, path, name in routable:
        if kind == "image":
            jobs.append(("image_agent", image_agent.run, path, name))
        else:
            jobs.append(("document_agent", document_agent.run, path, name))
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_timed, stage, fn, *args) for stage, fn, *args in jobs]
        results = [f.result() for f in futures]

    # 3. EvidenceStore (schema-validated boundary) ---------------------------
    store = EvidenceStore(claim_id=claim.claim_id)
    for evidences, reports in results:
        stages += reports
        for ev in evidences:
            try:
                store.add(Evidence.model_validate(ev.model_dump()))
            except (ValidationError, ValueError) as exc:
                stages.append(StageReport(stage="evidence_store", status=StageStatus.extraction_failed,
                                          message=f"Evidence rejected by the schema: {exc}"))
    store.stage_errors = [
        r for r in stages if r.status in (StageStatus.invalid_input, StageStatus.low_quality, StageStatus.extraction_failed)
    ]

    # 4. Consistency + fraud --------------------------------------------------
    store, ms = step("audit", audit.audit, store)
    stages.append(StageReport(stage="audit", status=StageStatus.ok, latency_ms=ms,
                              message=f"Consistency '{store.consistency.status}', fraud score {store.fraud.score:.2f}."))

    # 5. Contract retrieval ---------------------------------------------------
    index = contract.load_index()
    retrieved, ms = step("contract_rag", contract.retrieve, store, index)
    stages.append(StageReport(stage="contract_rag", status=StageStatus.ok, latency_ms=ms,
                              message="Retrieved clauses: " + ", ".join(c.clause_id for c in retrieved)))

    # 6. Blind arbiter + citation validator ----------------------------------
    # Both arbiters receive only the EvidenceStore and the retrieved clauses.
    if arbiter_mode == "llm":
        raw_decision, ms = step("arbiter", llm_arbiter.decide, store, retrieved, index, llm_client)
    else:
        raw_decision, ms = step("arbiter", arbiter.decide, store, retrieved)
    decision = citations.enforce(raw_decision, store, retrieved, index)
    stages.append(StageReport(stage="arbiter", status=decision.status, latency_ms=ms,
                              message=f"[{decision.arbiter}, {decision.attempts} attempt(s)] "
                              f"{decision.decision} / {decision.route}"
                              + (f" - invalid citations: {decision.validation_errors}" if decision.validation_errors else "")
                              + (f" - {'; '.join(decision.notes)}" if decision.notes else "")))

    # 7. Letter ---------------------------------------------------------------
    text = letter.draft(decision)

    return PipelineResult(
        claim_id=claim.claim_id,
        stages=stages,
        evidence_store=store,
        retrieved_clauses=retrieved,
        decision=decision,
        letter=text,
        latency_ms=round((time.perf_counter() - t0) * 1000, 3),
    )
