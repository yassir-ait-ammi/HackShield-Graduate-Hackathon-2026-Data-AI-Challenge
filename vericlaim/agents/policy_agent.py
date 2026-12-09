"""Policy specialist: turns the policy record into evidence."""

from __future__ import annotations

from ..models import Evidence, Policy, StageReport, StageStatus

STAGE = "policy_agent"


def run(policy: Policy | None, policy_id: str) -> tuple[list[Evidence], list[StageReport]]:
    if policy is None:
        return [], [
            StageReport(
                stage=STAGE,
                status=StageStatus.invalid_input,
                message=f"Police {policy_id!r} introuvable.",
                source_ref=f"policies#{policy_id}",
            )
        ]
    ref = f"policies#{policy.policy_id}"
    evidences = [
        Evidence(
            evidence_id="ev-policy-coverage",
            source_type="contract",
            source_ref=f"{ref}/coverage",
            claim=f"La police {policy.policy_id} couvre: {', '.join(policy.coverage) or 'aucune garantie listee'}.",
            confidence=1.0,
            attributes={"field": "coverage", "coverage": policy.coverage, "policy_id": policy.policy_id},
        ),
        Evidence(
            evidence_id="ev-policy-deductible",
            source_type="contract",
            source_ref=f"{ref}/deductible_eur",
            claim=f"La franchise de la police est de {policy.deductible_eur:g} EUR.",
            confidence=1.0,
            attributes={"field": "deductible", "deductible_eur": policy.deductible_eur},
        ),
    ]
    if policy.effective_from and policy.effective_to:
        evidences.append(
            Evidence(
                evidence_id="ev-policy-period",
                source_type="contract",
                source_ref=f"{ref}/effective_dates",
                claim=f"La police est en vigueur du {policy.effective_from} au {policy.effective_to}.",
                confidence=1.0,
                attributes={
                    "field": "period",
                    "effective_from": policy.effective_from.isoformat(),
                    "effective_to": policy.effective_to.isoformat(),
                },
            )
        )
        reports = [StageReport(stage=STAGE, status=StageStatus.ok, message="Police chargee.", source_ref=ref)]
    else:
        evidences.append(
            Evidence(
                evidence_id="ev-policy-period",
                source_type="contract",
                source_ref=f"{ref}/effective_dates",
                claim="Les dates de validite de la police ne sont pas fournies; garantie supposee active d'apres le formulaire.",
                confidence=0.8,
                attributes={"field": "period", "effective_from": None, "effective_to": None},
            )
        )
        reports = [
            StageReport(
                stage=STAGE,
                status=StageStatus.ok,
                message="Police chargee sans dates de validite (verification de periode impossible).",
                source_ref=ref,
            )
        ]
    return evidences, reports
