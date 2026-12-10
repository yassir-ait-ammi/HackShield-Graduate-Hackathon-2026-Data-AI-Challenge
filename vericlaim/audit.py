"""Consistency auditor and fraud aggregator.

Both read only the EvidenceStore. Fraud signals are explainable rules, each
citing the evidence ids it relies on. The score combines signal weights with a
noisy-OR: score = 1 - (1 - base) * prod(1 - w_i). A signal is never proof of
fraud (contract clause C-04): a high score only routes the claim to a human.
"""

from __future__ import annotations

from datetime import date

from . import scope
from .models import Consistency, Evidence, EvidenceStore, Fraud, FraudSignal, StageStatus

BASE_RISK = 0.05
FRAUD_REVIEW_THRESHOLD = 0.5
HUMAN_REVIEW_THRESHOLD = 0.3

# Material contradictions (C-04) force a fraud review whatever the score.
MATERIAL = {"estimate_predates_incident", "amount_mismatch_major"}

WEIGHTS = {
    "estimate_predates_incident": 0.35,
    "amount_mismatch_major": 0.30,
    "amount_mismatch_minor": 0.10,
    "severity_mismatch": 0.15,
    "declared_damage_not_visible": 0.15,
    "image_estimate_zone_mismatch": 0.15,
    "estimate_unrelated_to_declared_event": 0.10,
    "incident_soon_after_policy_start": 0.10,
}

SEVERITY_RANK = {"none": 0, "minor": 1, "moderate": 2, "severe": 3}
UNUSABLE = {StageStatus.invalid_input, StageStatus.low_quality, StageStatus.extraction_failed}


def risk_band(score: float, reliable: bool = True) -> str:
    if not reliable:
        return "unknown"
    if score >= FRAUD_REVIEW_THRESHOLD:
        return "high"
    if score >= HUMAN_REVIEW_THRESHOLD:
        return "medium"
    return "low"


def _field(store: EvidenceStore, field: str):
    return store.by_attr(field=field)


def _d(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def audit(store: EvidenceStore) -> EvidenceStore:
    # Deterministic contract-scope fact, citable by both arbiters.
    scope_result = scope.check(store)
    if scope_result is not None and not store.get("ev-contract-scope"):
        store.add(
            Evidence(
                evidence_id="ev-contract-scope",
                source_type="contract",
                source_ref="scope-check(ev-form-incident-type, ev-form-incident-date, ev-policy-coverage, ev-policy-period)",
                claim=scope_result["reason"],
                confidence=1.0,
                attributes={"field": "scope", **scope_result},
            )
        )

    signals: list[FraudSignal] = []
    issues: list[str] = []
    missing: list[str] = []

    date_ev = store.get("ev-form-incident-date")
    type_ev = store.get("ev-form-incident-type")
    desc_ev = store.get("ev-form-description")
    declared_amount_ev = store.get("ev-form-declared-amount")
    period_ev = store.get("ev-policy-period")
    images = [e for e in store.evidences if e.source_type == "image"]
    damaged_images = [e for e in images if e.attributes.get("severity") not in (None, "none")]
    amounts = _field(store, "estimate_amount")
    est_dates = _field(store, "estimate_date")
    est_zones = _field(store, "estimate_zone")

    incident_date = _d(date_ev.attributes.get("incident_date")) if date_ev else None
    declared_area = desc_ev.attributes.get("declared_area") if desc_ev else None
    incident_type = type_ev.attributes.get("incident_type") if type_ev else None

    # --- Required evidence (clause C-03) ---------------------------------
    # Damage evidence (estimate, photo) is only required for damage claims:
    # an excluded event such as a mechanical failure is decided on its type.
    is_damage_claim = incident_type not in (None, "mechanical_failure")
    if desc_ev is None:
        missing.append("incident description")
    if is_damage_claim and not amounts:
        missing.append("usable repair estimate")
    if is_damage_claim and not damaged_images:
        missing.append("photo showing the damage" if images else "damage photo")
    for err in store.stage_errors:
        if err.status in UNUSABLE:
            issues.append(f"{err.stage}: {err.message} ({err.source_ref})")

    # --- Is the estimate about the declared event? -----------------------
    estimate_area = next((z.attributes.get("area") for z in est_zones if z.attributes.get("area")), None)
    estimate_relevant = True
    if declared_area and estimate_area and declared_area != estimate_area:
        estimate_relevant = False
        signals.append(
            FraudSignal(
                code="estimate_unrelated_to_declared_event",
                weight=WEIGHTS["estimate_unrelated_to_declared_event"],
                description=(
                    f"The estimate covers area '{estimate_area}' while the declared incident "
                    f"concerns '{declared_area}'; the estimate is not used for cross-checks."
                ),
                evidence_ids=[est_zones[0].evidence_id, desc_ev.evidence_id],
            )
        )

    # --- Cross-checks between modalities ---------------------------------
    if estimate_relevant and incident_date:
        for ev in est_dates:
            est_date = _d(ev.attributes.get("estimate_date"))
            if est_date and est_date < incident_date:
                signals.append(
                    FraudSignal(
                        code="estimate_predates_incident",
                        weight=WEIGHTS["estimate_predates_incident"],
                        description=(
                            f"The estimate ({est_date}) predates the declared incident date "
                            f"({incident_date})."
                        ),
                        evidence_ids=[ev.evidence_id, date_ev.evidence_id],
                    )
                )

    if estimate_relevant and declared_amount_ev and amounts:
        declared = float(declared_amount_ev.attributes["amount_eur"])
        estimate = float(amounts[0].attributes["amount_eur"])
        if declared > 0 and estimate > 0:
            ratio = max(declared, estimate) / min(declared, estimate)
            if ratio > 2:
                code = "amount_mismatch_major"
            elif ratio > 1.3:
                code = "amount_mismatch_minor"
            else:
                code = None
            if code:
                signals.append(
                    FraudSignal(
                        code=code,
                        weight=WEIGHTS[code],
                        description=(
                            f"Declared amount {declared:g} EUR vs estimate {estimate:g} EUR (x{ratio:.1f} gap)."
                        ),
                        evidence_ids=[declared_amount_ev.evidence_id, amounts[0].evidence_id],
                    )
                )

    if desc_ev and desc_ev.attributes.get("declared_severity") and images:
        declared_sev = desc_ev.attributes["declared_severity"]
        observed = max(images, key=lambda e: SEVERITY_RANK.get(e.attributes.get("severity"), 0))
        observed_sev = observed.attributes.get("severity")
        observed_rank = SEVERITY_RANK.get(observed_sev, 0)
        if (declared_sev == "major" and observed_rank < 3) or (declared_sev == "minor" and observed_rank >= 3):
            signals.append(
                FraudSignal(
                    code="severity_mismatch",
                    weight=WEIGHTS["severity_mismatch"],
                    description=(
                        f"Declared severity '{declared_sev}' but severity observed on photo is '{observed_sev}'."
                    ),
                    evidence_ids=[desc_ev.evidence_id, observed.evidence_id],
                )
            )

    if declared_area and declared_area != "engine" and images:
        same_area = [e for e in images if e.attributes.get("area") == declared_area]
        if same_area and all(e.attributes.get("severity") == "none" for e in same_area):
            signals.append(
                FraudSignal(
                    code="declared_damage_not_visible",
                    weight=WEIGHTS["declared_damage_not_visible"],
                    description=f"Photos of the declared area ('{declared_area}') show no damage.",
                    evidence_ids=[desc_ev.evidence_id] + [e.evidence_id for e in same_area],
                )
            )

    if estimate_relevant and estimate_area and damaged_images:
        image_areas = {e.attributes.get("area") for e in damaged_images}
        if estimate_area not in image_areas:
            signals.append(
                FraudSignal(
                    code="image_estimate_zone_mismatch",
                    weight=WEIGHTS["image_estimate_zone_mismatch"],
                    description=(
                        f"The estimate covers '{estimate_area}' but the photos show damage on "
                        f"{sorted(a for a in image_areas if a)}."
                    ),
                    evidence_ids=[est_zones[0].evidence_id] + [e.evidence_id for e in damaged_images],
                )
            )

    if period_ev and incident_date and period_ev.attributes.get("effective_from"):
        start = _d(period_ev.attributes["effective_from"])
        if start and 0 <= (incident_date - start).days <= 30:
            signals.append(
                FraudSignal(
                    code="incident_soon_after_policy_start",
                    weight=WEIGHTS["incident_soon_after_policy_start"],
                    description=f"Incident occurred {(incident_date - start).days} day(s) after the policy start date.",
                    evidence_ids=[date_ev.evidence_id, period_ev.evidence_id],
                )
            )

    # --- Score and consistency status ------------------------------------
    survival = 1 - BASE_RISK
    for s in signals:
        survival *= 1 - s.weight
    score = round(1 - survival, 3)

    contradictions = [s.description for s in signals if s.code in MATERIAL]
    weak = [s.description for s in signals if s.code not in MATERIAL]
    reliable = not missing

    if contradictions:
        status = "inconsistent"
    elif missing or issues or weak:
        status = "ambiguous"
    else:
        status = "consistent"

    store.fraud = Fraud(
        score=score,
        signals=[f"{s.code}: {s.description} [{', '.join(s.evidence_ids)}]" for s in signals],
        details=signals,
        reliable=reliable,
    )
    store.consistency = Consistency(
        status=status,
        issues=issues + weak + contradictions + [f"Missing evidence: {m}" for m in missing],
        missing_evidence=missing,
        contradictions=contradictions,
    )
    return store
