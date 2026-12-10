"""Deterministic contract-scope check, shared by the audit and both arbiters.

Answers: is this incident type covered by the policy, and did it happen
within the policy dates? Facts only, read from the EvidenceStore.
"""

from __future__ import annotations

from .models import EvidenceStore

# Incident type -> policy coverage key. Types mapped to None are excluded.
COVERAGE_FOR_TYPE = {
    "collision": "collision_damage",
    "theft": "theft",
    "glass": "glass",
    "mechanical_failure": None,
}
EXCLUSION_CLAUSE = {"mechanical_failure": "C-02"}


def check(store: EvidenceStore) -> dict | None:
    """Return {in_scope, clause, reason}, or None when the facts are missing."""
    type_ev, date_ev = store.get("ev-form-incident-type"), store.get("ev-form-incident-date")
    coverage_ev, period_ev = store.get("ev-policy-coverage"), store.get("ev-policy-period")
    if not (type_ev and date_ev and coverage_ev):
        return None
    incident_type = type_ev.attributes["incident_type"]
    incident_date = date_ev.attributes["incident_date"]

    if incident_type in EXCLUSION_CLAUSE:
        clause = EXCLUSION_CLAUSE[incident_type]
        return {"in_scope": False, "clause": clause,
                "reason": f"Incident type '{incident_type}' is excluded from coverage by clause {clause}."}
    needed = COVERAGE_FOR_TYPE.get(incident_type)
    if needed is None:
        return {"in_scope": None, "clause": None,
                "reason": f"Incident type '{incident_type}' is not in the known taxonomy."}
    if needed not in coverage_ev.attributes.get("coverage", []):
        return {"in_scope": False, "clause": "C-01",
                "reason": f"Incident type '{incident_type}' needs '{needed}' coverage, which the policy does not include."}
    start = period_ev.attributes.get("effective_from") if period_ev else None
    end = period_ev.attributes.get("effective_to") if period_ev else None
    if start and end and not (start <= incident_date <= end):
        return {"in_scope": False, "clause": "C-01",
                "reason": f"Incident date {incident_date} is outside the policy period {start} to {end}."}
    period_text = f"within the policy period {start} to {end}" if start else "(policy period not provided)"
    return {"in_scope": True, "clause": None,
            "reason": f"Incident type '{incident_type}' is covered by the policy ('{needed}'); "
                      f"incident date {incident_date} is {period_text}. Not excluded."}
