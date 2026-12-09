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
        absent = [n for n, e in [("type", type_ev), ("date", date_ev), ("police", coverage_ev)] if not e]
        b.say(
            f"Le dossier ne peut pas etre evalue: element(s) indispensable(s) absent(s) ({', '.join(absent)}).",
            b.ev("ev-form-incident-type"), b.ev("ev-form-incident-date"), b.ev("ev-policy-coverage"), b.clause("C-03"),
        )
        return record("undetermined", "human_review", 0.5,
                      "Dossier incomplet ou invalide: transmission a un gestionnaire.")

    incident_type = type_ev.attributes["incident_type"]
    incident_date = date.fromisoformat(date_ev.attributes["incident_date"])
    coverage = coverage_ev.attributes.get("coverage", [])

    # 2. Exclusions and policy scope -----------------------------------------
    if incident_type in EXCLUSION_CLAUSE:
        cid = EXCLUSION_CLAUSE[incident_type]
        b.say(f"Le sinistre declare est de type '{incident_type}'.", type_ev.evidence_id)
        b.say(f"La clause {cid} exclut ce type d'evenement de la garantie collision.", b.clause(cid))
        b.say("La police ne liste pas de garantie applicable a cet evenement.", coverage_ev.evidence_id)
        if fraud.details:
            b.say(
                "Des signaux faibles sont presents mais aucun paiement n'est en jeu; ils sont conserves pour information.",
                *sorted({i for s in fraud.details for i in s.evidence_ids}),
            )
        conf = min(type_ev.confidence, coverage_ev.confidence) * 0.95
        return record("not_covered", "automatic", conf,
                      f"Sinistre non couvert: evenement de type '{incident_type}' exclu par la clause {cid}.", 0.0)

    needed = COVERAGE_FOR_TYPE.get(incident_type, "unknown")
    if needed == "unknown":
        b.say(f"Type de sinistre '{incident_type}' non reconnu par le referentiel.", type_ev.evidence_id, b.clause("C-03"))
        return record("undetermined", "human_review", 0.4, "Type de sinistre inconnu: revue humaine.")
    if needed not in coverage:
        b.say(f"Le sinistre de type '{incident_type}' releve de la garantie '{needed}'.", type_ev.evidence_id, b.clause("C-01"))
        b.say(f"La police ne comporte pas la garantie '{needed}'.", coverage_ev.evidence_id)
        return record("not_covered", "automatic", 0.95,
                      f"Sinistre non couvert: la garantie '{needed}' n'est pas souscrite.", 0.0)

    if period_ev and period_ev.attributes.get("effective_from"):
        start = date.fromisoformat(period_ev.attributes["effective_from"])
        end = date.fromisoformat(period_ev.attributes["effective_to"])
        if not (start <= incident_date <= end):
            b.say(f"Le sinistre date du {incident_date}.", date_ev.evidence_id)
            b.say(f"La police n'est en vigueur que du {start} au {end}.", period_ev.evidence_id)
            b.say("La clause C-01 exige que le sinistre survienne pendant la periode de validite.", b.clause("C-01"))
            return record("not_covered", "automatic", 0.95,
                          "Sinistre non couvert: survenu hors de la periode de validite de la police.", 0.0)

    # 3. Missing or unusable evidence ----------------------------------------
    consistency = store.consistency
    unusable = [e for e in store.stage_errors if e.status in
                (StageStatus.invalid_input, StageStatus.low_quality, StageStatus.extraction_failed)]
    if consistency.missing_evidence or unusable:
        if consistency.missing_evidence:
            b.say(
                "Pieces manquantes ou insuffisantes: " + ", ".join(consistency.missing_evidence) + ".",
                b.clause("C-03"),
            )
        for err in unusable:
            b.say(f"Piece inexploitable ({err.status.value}): {err.message}", b.clause("C-03"))
        b.say(
            "Une piece manquante ne prouve pas une fraude; aucune conclusion de couverture n'est tiree.",
            b.clause("C-03"),
            *[s.evidence_ids[0] for s in fraud.details][:3],
        )
        return record("undetermined", "human_review", 0.6,
                      "Elements de preuve insuffisants: transmission en revue humaine (clause C-03).")

    # 4. Material contradictions / high risk ---------------------------------
    if consistency.contradictions or fraud.score >= FRAUD_REVIEW_THRESHOLD:
        for s in fraud.details:
            b.say(f"Signal '{s.code}': {s.description}", *s.evidence_ids)
        b.say(
            "Ces contradictions imposent une revue fraude; un signal n'est pas a lui seul une preuve de fraude.",
            b.clause("C-04"),
        )
        b.say("La couverture collision suppose des dommages coherents avec l'evenement declare.", b.clause("C-01"))
        return record("undetermined", "fraud_review", 0.7,
                      f"Contradictions materielles detectees (score de risque {fraud.score:.2f}): "
                      "revue fraude par un gestionnaire, sans conclusion automatique.")

    # 5. Remaining doubt -----------------------------------------------------
    if fraud.score >= HUMAN_REVIEW_THRESHOLD or consistency.status != "consistent":
        for s in fraud.details:
            b.say(f"Signal faible '{s.code}': {s.description}", *s.evidence_ids)
        b.say("Les incoherences restantes justifient une verification humaine.", b.clause("C-04"))
        return record("undetermined", "human_review", 0.6,
                      "Doutes residuels sur la coherence du dossier: revue humaine.")

    # 6. Covered -------------------------------------------------------------
    amount_ev = store.by_attr(field="estimate_amount")[0]
    deductible_ev = store.get("ev-policy-deductible")
    damaged = [e for e in store.evidences if e.source_type == "image" and e.attributes.get("severity") not in (None, "none")]
    estimate = float(amount_ev.attributes["amount_eur"])
    deductible = float(deductible_ev.attributes["deductible_eur"]) if deductible_ev else 0.0
    eligible = max(0.0, estimate - deductible)

    b.say(f"Sinistre de type collision survenu le {incident_date}, garantie collision souscrite.",
          date_ev.evidence_id, type_ev.evidence_id, coverage_ev.evidence_id, period_ev.evidence_id if period_ev else None)
    b.say("Les photos confirment un dommage coherent avec l'evenement declare.",
          *[e.evidence_id for e in damaged], b.ev("ev-form-description"), b.clause("C-01"))
    b.say(f"Le devis de reparation s'eleve a {estimate:g} EUR.", amount_ev.evidence_id)
    b.say(f"La franchise de {deductible:g} EUR est deduite: montant eligible {eligible:g} EUR.",
          b.ev("ev-policy-deductible"), b.clause("C-05"))

    used = [amount_ev, coverage_ev, date_ev, *damaged]
    confidence = min(e.confidence for e in used) * (1 - fraud.score / 2)
    return record(
        "covered", "automatic", confidence,
        f"Collision couverte. Le montant eligible est le devis de {estimate:g} EUR moins la franchise de "
        f"{deductible:g} EUR, soit {eligible:g} EUR.",
        eligible,
    )
