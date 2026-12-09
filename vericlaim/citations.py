"""Citation validator: rejects any decision that cites something that does not exist.

Checks, in order:
1. every reasoning step cites at least one source;
2. every evidence id exists in the EvidenceStore;
3. every clause id exists in the contract AND was retrieved for this claim;
4. the decision's citation list equals the union of the step citations.

A rejected decision is never shown as valid: it is downgraded to
`citation_invalid` and routed to human review, with the errors attached.
"""

from __future__ import annotations

import re

from .contract import ContractIndex
from .models import DecisionRecord, EvidenceStore, RetrievedClause, StageStatus

CLAUSE_ID = re.compile(r"^C-\d+$")


def validate(
    decision: DecisionRecord,
    store: EvidenceStore,
    retrieved: list[RetrievedClause],
    index: ContractIndex,
) -> list[str]:
    errors: list[str] = []
    evidence_ids = store.ids()
    retrieved_ids = {c.clause_id for c in retrieved}

    for i, step in enumerate(decision.reasoning):
        if not step.citations:
            errors.append(f"etape {i + 1} sans citation: {step.statement!r}")
        for cid in step.citations:
            if CLAUSE_ID.match(cid):
                if cid not in index.by_id:
                    errors.append(f"clause inexistante dans le contrat: {cid}")
                elif cid not in retrieved_ids:
                    errors.append(f"clause {cid} citee mais non retrouvee par la recherche documentaire")
            elif cid not in evidence_ids:
                errors.append(f"evidence_id inexistant dans l'EvidenceStore: {cid}")

    step_citations = {c for s in decision.reasoning for c in s.citations}
    if set(decision.citations) != step_citations:
        errors.append("la liste de citations ne correspond pas aux etapes du raisonnement")
    if not decision.citations:
        errors.append("decision sans aucune citation")
    return errors


def enforce(
    decision: DecisionRecord,
    store: EvidenceStore,
    retrieved: list[RetrievedClause],
    index: ContractIndex,
) -> DecisionRecord:
    errors = validate(decision, store, retrieved, index)
    if not errors:
        return decision
    return decision.model_copy(
        update={
            "decision": "undetermined",
            "route": "human_review",
            "needs_human_review": True,
            "eligible_amount_eur": None,
            "status": StageStatus.citation_invalid,
            "validation_errors": errors,
            "confidence": 0.0,
            "explanation": "Decision rejetee par le validateur de citations: revue humaine requise. "
            + decision.explanation,
        }
    )
