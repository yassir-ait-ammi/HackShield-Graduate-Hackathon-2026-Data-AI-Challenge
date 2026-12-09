"""Form specialist: turns the structured claim form into evidence."""

from __future__ import annotations

from datetime import date

from ..models import ClaimInput, Evidence, StageReport, StageStatus
from ..text_utils import area_of, declared_severity

STAGE = "form_agent"


def run(claim: ClaimInput) -> tuple[list[Evidence], list[StageReport]]:
    evidences: list[Evidence] = []
    reports: list[StageReport] = []

    try:
        incident_date = date.fromisoformat(claim.incident.date)
        evidences.append(
            Evidence(
                evidence_id="ev-form-incident-date",
                source_type="form",
                source_ref="claim#/incident/date",
                claim=f"The declared incident date is {incident_date.isoformat()}.",
                confidence=1.0,
                attributes={"field": "incident_date", "incident_date": incident_date.isoformat()},
            )
        )
    except ValueError:
        reports.append(
            StageReport(
                stage=STAGE,
                status=StageStatus.invalid_input,
                message=f"Invalid incident date: {claim.incident.date!r}",
                source_ref="claim#/incident/date",
            )
        )

    evidences.append(
        Evidence(
            evidence_id="ev-form-incident-type",
            source_type="form",
            source_ref="claim#/incident/type",
            claim=f"The declared incident type is '{claim.incident.type}'.",
            confidence=1.0,
            attributes={"field": "incident_type", "incident_type": claim.incident.type},
        )
    )

    if claim.incident.description:
        evidences.append(
            Evidence(
                evidence_id="ev-form-description",
                source_type="form",
                source_ref="claim#/incident/description",
                claim=f"Declared description: \"{claim.incident.description}\"",
                confidence=1.0,
                attributes={
                    "field": "description",
                    "declared_area": area_of(claim.incident.description),
                    "declared_severity": declared_severity(claim.incident.description),
                },
            )
        )
    else:
        reports.append(
            StageReport(
                stage=STAGE,
                status=StageStatus.needs_human_review,
                message="Incident description missing (required by clause C-03).",
                source_ref="claim#/incident/description",
            )
        )

    if claim.estimated_amount_eur is not None:
        evidences.append(
            Evidence(
                evidence_id="ev-form-declared-amount",
                source_type="form",
                source_ref="claim#/estimated_amount_eur",
                claim=f"The amount estimated by the policyholder is {claim.estimated_amount_eur:g} EUR.",
                confidence=1.0,
                attributes={"field": "declared_amount", "amount_eur": claim.estimated_amount_eur},
            )
        )

    if not reports:
        reports.append(StageReport(stage=STAGE, status=StageStatus.ok, message=f"{len(evidences)} field(s) read."))
    return evidences, reports
