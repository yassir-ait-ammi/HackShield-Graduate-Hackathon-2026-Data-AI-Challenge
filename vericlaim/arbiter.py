"""Blind arbiter: decides from the EvidenceStore and retrieved clauses only.

It has no access to the claim files (its signature takes no path), and every
reasoning step must cite evidence ids or clause ids. The decision rules follow
the synthetic contract, in this priority order:

1. the claim cannot be evaluated (unknown policy, invalid date) -> human review;
2. the event is excluded or outside the policy -> not covered (C-02 / C-01);
3. required evidence missing or unusable -> human review (C-03);
4. material contradictions or high fraud score -> fraud review (C-04);
5. remaining doubt (weak signals, medium score) -> human review;
6. otherwise covered, eligible amount = estimate - deductible (C-01, C-05).
"""

from __future__ import annotations

from datetime import date

from .audit import FRAUD_REVIEW_THRESHOLD, HUMAN_REVIEW_THRESHOLD, risk_band
from .models import DecisionRecord, EvidenceStore, ReasoningStep, RetrievedClause, StageStatus

# Incident type -> policy coverage key. Types mapped to None are excluded.
COVERAGE_FOR_TYPE = {
    "collision": "collision_damage",
    "theft": "theft",
    "glass": "glass",
    "mechanical_failure": None,
}
EXCLUSION_CLAUSE = {"mechanical_failure": "C-02"}


class _Builder:
    def __init__(self, store: EvidenceStore, clauses: list[RetrievedClause]):
        self.store = store
        self.retrieved = {c.clause_id for c in clauses}
        self.steps: list[ReasoningStep] = []

    def say(self, statement: str, *citations: str | None) -> None:
        self.steps.append(ReasoningStep(statement=statement, citations=[c for c in citations if c]))

    def ev(self, evidence_id: str) -> str | None:
        return evidence_id if self.store.get(evidence_id) else None

    def clause(self, clause_id: str) -> str:
        # Cited even if not retrieved: the validator will then reject it, which
        # keeps a retrieval miss visible instead of hiding it.
        return clause_id


def decide(store: EvidenceStore, clauses: list[RetrievedClause]) -> DecisionRecord:
    b = _Builder(store, clauses)
    fraud = store.fraud
    band = risk_band(fraud.score, fraud.reliable)

    def record(decision, route, confidence, explanation, amount=None) -> DecisionRecord:
        citations = sorted({c for s in b.steps for c in s.citations})
        return DecisionRecord(
            claim_id=store.claim_id,
            decision=decision,
            route=route,
            fraud_score=fraud.score,
            fraud_risk=band,
            fraud_signals=[s.code for s in fraud.details],
            eligible_amount_eur=amount,
            citations=citations,
            confidence=round(confidence, 2),
            needs_human_review=route != "automatic",
            explanation=explanation,
            reasoning=b.steps,
            status=StageStatus.ok if route == "automatic" else StageStatus.needs_human_review,
        )

    type_ev = store.get("ev-form-incident-type")
    date_ev = store.get("ev-form-incident-date")
    coverage_ev = store.get("ev-policy-coverage")
    period_ev = store.get("ev-policy-period")

    # 1. Not evaluable --------------------------------------------------------
    if not (type_ev and date_ev and coverage_ev):
        absent = [n for n, e in [("type", type_ev), ("date", date_ev), ("policy", coverage_ev)] if not e]
        b.say(
            f"The claim cannot be evaluated: required element(s) missing ({', '.join(absent)}).",
            b.ev("ev-form-incident-type"), b.ev("ev-form-incident-date"), b.ev("ev-policy-coverage"), b.clause("C-03"),
        )
        return record("undetermined", "human_review", 0.5,
                      "Incomplete or invalid claim: referred to a claims handler.")

    incident_type = type_ev.attributes["incident_type"]
    incident_date = date.fromisoformat(date_ev.attributes["incident_date"])
    coverage = coverage_ev.attributes.get("coverage", [])

    # 2. Exclusions and policy scope -----------------------------------------
    if incident_type in EXCLUSION_CLAUSE:
        cid = EXCLUSION_CLAUSE[incident_type]
        b.say(f"The declared incident type is '{incident_type}'.", type_ev.evidence_id)
        b.say(f"Clause {cid} excludes this type of event from collision coverage.", b.clause(cid))
        b.say("The policy lists no coverage applicable to this event.", coverage_ev.evidence_id)
        if fraud.details:
            b.say(
                "Weak signals are present but no payment is at stake; they are kept for information.",
                *sorted({i for s in fraud.details for i in s.evidence_ids}),
            )
        conf = min(type_ev.confidence, coverage_ev.confidence) * 0.95
        return record("not_covered", "automatic", conf,
                      f"Claim not covered: '{incident_type}' events are excluded by clause {cid}.", 0.0)

    needed = COVERAGE_FOR_TYPE.get(incident_type, "unknown")
    if needed == "unknown":
        b.say(f"Incident type '{incident_type}' is not recognized by the taxonomy.", type_ev.evidence_id, b.clause("C-03"))
        return record("undetermined", "human_review", 0.4, "Unknown incident type: human review.")
    if needed not in coverage:
        b.say(f"A '{incident_type}' incident falls under the '{needed}' coverage.", type_ev.evidence_id, b.clause("C-01"))
        b.say(f"The policy does not include '{needed}' coverage.", coverage_ev.evidence_id)
        return record("not_covered", "automatic", 0.95,
                      f"Claim not covered: '{needed}' coverage was not purchased.", 0.0)

    if period_ev and period_ev.attributes.get("effective_from"):
        start = date.fromisoformat(period_ev.attributes["effective_from"])
        end = date.fromisoformat(period_ev.attributes["effective_to"])
        if not (start <= incident_date <= end):
            b.say(f"The incident occurred on {incident_date}.", date_ev.evidence_id)
            b.say(f"The policy is only in force from {start} to {end}.", period_ev.evidence_id)
            b.say("Clause C-01 requires the incident to occur within the policy effective dates.", b.clause("C-01"))
            return record("not_covered", "automatic", 0.95,
                          "Claim not covered: the incident occurred outside the policy effective dates.", 0.0)

    # 3. Missing or unusable evidence ----------------------------------------
    consistency = store.consistency
    unusable = [e for e in store.stage_errors if e.status in
                (StageStatus.invalid_input, StageStatus.low_quality, StageStatus.extraction_failed)]
    if consistency.missing_evidence or unusable:
        if consistency.missing_evidence:
            b.say(
                "Missing or insufficient evidence: " + ", ".join(consistency.missing_evidence) + ".",
                b.clause("C-03"),
            )
        for err in unusable:
            b.say(f"Unusable attachment ({err.status.value}): {err.message}", b.clause("C-03"))
        b.say(
            "Missing evidence does not prove fraud; no coverage conclusion is drawn.",
            b.clause("C-03"),
            *[s.evidence_ids[0] for s in fraud.details][:3],
        )
        return record("undetermined", "human_review", 0.6,
                      "Insufficient evidence: referred to human review (clause C-03).")

    # 4. Material contradictions / high risk ---------------------------------
    if consistency.contradictions or fraud.score >= FRAUD_REVIEW_THRESHOLD:
        for s in fraud.details:
            b.say(f"Signal '{s.code}': {s.description}", *s.evidence_ids)
        b.say(
            "These contradictions require a fraud review; a signal alone is not proof of fraud.",
            b.clause("C-04"),
        )
        b.say("Collision coverage requires damage consistent with the declared event.", b.clause("C-01"))
        return record("undetermined", "fraud_review", 0.7,
                      f"Material contradictions detected (risk score {fraud.score:.2f}): "
                      "fraud review by a claims handler, no automatic conclusion.")

    # 5. Remaining doubt -----------------------------------------------------
    if fraud.score >= HUMAN_REVIEW_THRESHOLD or consistency.status != "consistent":
        for s in fraud.details:
            b.say(f"Weak signal '{s.code}': {s.description}", *s.evidence_ids)
        b.say("The remaining inconsistencies justify a human check.", b.clause("C-04"))
        return record("undetermined", "human_review", 0.6,
                      "Residual doubts about claim consistency: human review.")

    # 6. Covered -------------------------------------------------------------
    amount_ev = store.by_attr(field="estimate_amount")[0]
    deductible_ev = store.get("ev-policy-deductible")
    damaged = [e for e in store.evidences if e.source_type == "image" and e.attributes.get("severity") not in (None, "none")]
    estimate = float(amount_ev.attributes["amount_eur"])
    deductible = float(deductible_ev.attributes["deductible_eur"]) if deductible_ev else 0.0
    eligible = max(0.0, estimate - deductible)

    b.say(f"Collision incident on {incident_date}; collision coverage is in place.",
          date_ev.evidence_id, type_ev.evidence_id, coverage_ev.evidence_id, period_ev.evidence_id if period_ev else None)
    b.say("The photos confirm damage consistent with the declared event.",
          *[e.evidence_id for e in damaged], b.ev("ev-form-description"), b.clause("C-01"))
    b.say(f"The repair estimate amounts to {estimate:g} EUR.", amount_ev.evidence_id)
    b.say(f"The {deductible:g} EUR deductible is subtracted: eligible amount {eligible:g} EUR.",
          b.ev("ev-policy-deductible"), b.clause("C-05"))

    used = [amount_ev, coverage_ev, date_ev, *damaged]
    confidence = min(e.confidence for e in used) * (1 - fraud.score / 2)
    return record(
        "covered", "automatic", confidence,
        f"Collision covered. The eligible amount is the {estimate:g} EUR estimate minus the "
        f"{deductible:g} EUR deductible, i.e. {eligible:g} EUR.",
        eligible,
    )
