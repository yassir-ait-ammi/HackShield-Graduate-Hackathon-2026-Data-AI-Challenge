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
                message=f"Policy {policy_id!r} not found.",
                source_ref=f"policies#{policy_id}",
            )
        ]
    ref = f"policies#{policy.policy_id}"
    evidences = [
        Evidence(
            evidence_id="ev-policy-coverage",
            source_type="contract",
            source_ref=f"{ref}/coverage",
            claim=f"Policy {policy.policy_id} covers: {', '.join(policy.coverage) or 'no listed coverage'}.",
            confidence=1.0,
            attributes={"field": "coverage", "coverage": policy.coverage, "policy_id": policy.policy_id},
        ),
        Evidence(
            evidence_id="ev-policy-deductible",
            source_type="contract",
            source_ref=f"{ref}/deductible_eur",
            claim=f"The policy deductible is {policy.deductible_eur:g} EUR.",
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
                claim=f"The policy is in force from {policy.effective_from} to {policy.effective_to}.",
                confidence=1.0,
                attributes={
                    "field": "period",
                    "effective_from": policy.effective_from.isoformat(),
                    "effective_to": policy.effective_to.isoformat(),
                },
            )
        )
        reports = [StageReport(stage=STAGE, status=StageStatus.ok, message="Policy loaded.", source_ref=ref)]
    else:
        evidences.append(
            Evidence(
                evidence_id="ev-policy-period",
                source_type="contract",
                source_ref=f"{ref}/effective_dates",
                claim="Policy effective dates not provided; coverage assumed active based on the claim form.",
                confidence=0.8,
                attributes={"field": "period", "effective_from": None, "effective_to": None},
            )
        )
        reports = [
            StageReport(
                stage=STAGE,
                status=StageStatus.ok,
                message="Policy loaded without effective dates (period check not possible).",
                source_ref=ref,
            )
        ]
    return evidences, reports
