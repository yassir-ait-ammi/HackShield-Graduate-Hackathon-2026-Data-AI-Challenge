"""Typed data contracts for the VeriClaim pipeline.

The EvidenceStore mirrors contracts/evidence-store.schema.json. It is the only
object the arbiter is allowed to read.
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------

AttachmentType = Literal["image", "pdf", "text", "unknown"]


class Attachment(BaseModel):
    path: str
    type: AttachmentType = "unknown"


class Incident(BaseModel):
    date: str
    type: str
    description: str = ""


class Policy(BaseModel):
    policy_id: str
    product: str | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    coverage: list[str] = Field(default_factory=list)
    deductible_eur: float = 0


class ClaimInput(BaseModel):
    claim_id: str
    policy_id: str
    incident: Incident
    estimated_amount_eur: float | None = None
    attachments: list[Attachment] = Field(default_factory=list)
    reported_by: str | None = None
    declared_at: str | None = None
    base_dir: str = "."

    def resolve(self, attachment: Attachment) -> Path:
        return (Path(self.base_dir) / attachment.path).resolve()


# ---------------------------------------------------------------------------
# Stage states (ARCHITECTURE.md "Etats d'erreur minimaux")
# ---------------------------------------------------------------------------


class StageStatus(str, Enum):
    ok = "ok"
    invalid_input = "invalid_input"
    low_quality = "low_quality"
    extraction_failed = "extraction_failed"
    citation_invalid = "citation_invalid"
    needs_human_review = "needs_human_review"
    skipped = "skipped"


class StageReport(BaseModel):
    stage: str
    status: StageStatus
    message: str = ""
    source_ref: str | None = None
    latency_ms: float = 0.0


# ---------------------------------------------------------------------------
# EvidenceStore (contracts/evidence-store.schema.json)
# ---------------------------------------------------------------------------


class Evidence(BaseModel):
    evidence_id: str = Field(pattern=r"^ev-[a-z0-9-]+$")
    source_type: Literal["form", "image", "pdf", "audio", "contract"]
    source_ref: str | None = None
    claim: str
    confidence: float = Field(ge=0, le=1)
    attributes: dict = Field(default_factory=dict)


class FraudSignal(BaseModel):
    code: str
    weight: float
    description: str
    evidence_ids: list[str]


class Fraud(BaseModel):
    score: float = Field(ge=0, le=1)
    signals: list[str] = Field(default_factory=list)
    # Extension (allowed by the schema): structured, citable signals.
    details: list[FraudSignal] = Field(default_factory=list)
    reliable: bool = True


class Consistency(BaseModel):
    status: Literal["consistent", "ambiguous", "inconsistent"]
    issues: list[str] = Field(default_factory=list)
    # Extension: what is missing / unreadable, and material contradictions.
    missing_evidence: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)


class EvidenceStore(BaseModel):
    claim_id: str
    domain: Literal["auto"] = "auto"
    evidences: list[Evidence] = Field(default_factory=list)
    fraud: Fraud = Field(default_factory=lambda: Fraud(score=0.0))
    consistency: Consistency = Field(
        default_factory=lambda: Consistency(status="consistent")
    )
    # Extension: failures reported by specialists (no raw content).
    stage_errors: list[StageReport] = Field(default_factory=list)

    def get(self, evidence_id: str) -> Evidence | None:
        return next((e for e in self.evidences if e.evidence_id == evidence_id), None)

    def ids(self) -> set[str]:
        return {e.evidence_id for e in self.evidences}

    def by_attr(self, **kwargs) -> list[Evidence]:
        return [
            e
            for e in self.evidences
            if all(e.attributes.get(k) == v for k, v in kwargs.items())
        ]

    def add(self, evidence: Evidence) -> None:
        if evidence.evidence_id in self.ids():
            raise ValueError(f"duplicate evidence_id {evidence.evidence_id}")
        self.evidences.append(evidence)


# ---------------------------------------------------------------------------
# Contract retrieval and decision
# ---------------------------------------------------------------------------


class Clause(BaseModel):
    clause_id: str
    title: str
    text: str


class RetrievedClause(BaseModel):
    clause_id: str
    title: str
    text: str
    score: float
    query: str


class ReasoningStep(BaseModel):
    statement: str
    citations: list[str]


Decision = Literal["covered", "not_covered", "undetermined"]
Route = Literal["automatic", "human_review", "fraud_review"]


class DecisionRecord(BaseModel):
    claim_id: str
    decision: Decision
    route: Route
    fraud_score: float
    fraud_risk: Literal["low", "medium", "high", "unknown"]
    fraud_signals: list[str]
    eligible_amount_eur: float | None
    citations: list[str]
    confidence: float
    needs_human_review: bool
    explanation: str
    reasoning: list[ReasoningStep]
    status: StageStatus = StageStatus.ok
    validation_errors: list[str] = Field(default_factory=list)
    # Which arbiter produced the decision ("rules", "llm:<model>", or a fallback).
    arbiter: str = "rules"
    attempts: int = 1
    notes: list[str] = Field(default_factory=list)
    # LLM only: what each attempt proposed and why it was rejected.
    llm_trace: list[dict] = Field(default_factory=list)
