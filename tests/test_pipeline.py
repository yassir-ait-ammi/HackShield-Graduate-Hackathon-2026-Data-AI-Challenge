"""Automated tests: the 4 reference cases, perturbations, traceability guarantees."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from vericlaim import arbiter, citations, contract, loader, orchestrator, perturb
from vericlaim.models import EvidenceStore, ReasoningStep, StageStatus

DEV = {c.case_id: c for c in perturb.dev_cases()}


def run(case: perturb.Case):
    return orchestrator.run(case.claim, case.policy)


# --- The four reference cases (EVALUATOR_GUIDE.md) -------------------------


def test_syn_001_covered_with_deductible():
    d = run(DEV["CLM-SYN-001"]).decision
    assert (d.decision, d.route) == ("covered", "automatic")
    assert d.eligible_amount_eur == 1850 - 300
    assert {"C-01", "C-05"} <= set(d.citations)
    assert d.fraud_risk == "low"
    assert not d.needs_human_review


def test_syn_002_missing_evidence_goes_to_human_without_conclusion():
    d = run(DEV["CLM-SYN-002"]).decision
    assert (d.decision, d.route) == ("undetermined", "human_review")
    assert "C-03" in d.citations
    assert d.eligible_amount_eur is None
    assert d.fraud_risk == "unknown"  # missing evidence is not proof of fraud


def test_syn_003_contradictions_go_to_fraud_review_without_accusation():
    r = run(DEV["CLM-SYN-003"])
    d = r.decision
    assert (d.decision, d.route) == ("undetermined", "fraud_review")
    assert {"C-01", "C-04"} <= set(d.citations)
    assert {"estimate_predates_incident", "amount_mismatch_major"} <= set(d.fraud_signals)
    assert r.evidence_store.consistency.status == "inconsistent"
    assert "fraud proven" not in d.explanation.lower()  # never states fraud as a fact


def test_syn_004_exclusion_cites_c02():
    d = run(DEV["CLM-SYN-004"]).decision
    assert (d.decision, d.route) == ("not_covered", "automatic")
    assert "C-02" in d.citations
    assert d.fraud_risk == "low"


def test_sample_claim_matches_expected_evidence():
    claim, policy = loader.load_sample_claim()
    r = orchestrator.run(claim, policy)
    assert r.decision.decision == "covered"
    assert r.decision.eligible_amount_eur == 1550
    store = r.evidence_store
    assert store.get("ev-form-incident-date").attributes["incident_date"] == "2026-11-17"
    assert store.get("ev-image-damage-left-side").attributes["zone"] == "portiere avant gauche"
    assert store.get("ev-image-damage-front-bumper").attributes["severity"] == "none"


# --- Held-out perturbations ------------------------------------------------


@pytest.fixture(scope="module")
def perturbed(tmp_path_factory):
    return perturb.build(tmp_path_factory.mktemp("perturb"))


def test_all_perturbations_route_as_expected(perturbed):
    failures = []
    for case in perturbed:
        d = run(case).decision
        ok = (
            d.decision == case.expected_decision
            and d.route == case.expected_route
            and set(case.required_citations) <= set(d.citations)
            and d.status != StageStatus.citation_invalid
        )
        if not ok:
            failures.append((case.case_id, d.decision, d.route, d.citations))
    assert not failures


def test_unreadable_file_stays_observable(perturbed):
    case = next(c for c in perturbed if c.case_id == "PRT-02")
    r = run(case)
    errors = [s for s in r.stages if s.status == StageStatus.low_quality]
    assert errors and errors[0].source_ref == "corrupted-photo.jpg"
    assert r.evidence_store.stage_errors  # failure travels with the EvidenceStore


# --- Traceability ------------------------------------------------------------


def test_every_citation_exists():
    index = contract.load_index()
    for case in DEV.values():
        r = run(case)
        for cid in r.decision.citations:
            assert cid in r.evidence_store.ids() or cid in index.by_id
        assert all(step.citations for step in r.decision.reasoning)


@pytest.mark.parametrize("fake", ["ev-invented-proof", "C-99"])
def test_invented_citation_is_rejected(fake):
    r = run(DEV["CLM-SYN-001"])
    d = r.decision.model_copy(deep=True)
    d.reasoning.append(ReasoningStep(statement="Unsupported statement.", citations=[fake]))
    d.citations = sorted(set(d.citations) | {fake})
    out = citations.enforce(d, r.evidence_store, r.retrieved_clauses, contract.load_index())
    assert out.status == StageStatus.citation_invalid
    assert out.route == "human_review" and out.decision == "undetermined"
    assert any(fake in e for e in out.validation_errors)


def test_unretrieved_clause_is_rejected():
    r = run(DEV["CLM-SYN-001"])
    retrieved_without_c05 = [c for c in r.retrieved_clauses if c.clause_id != "C-05"]
    out = citations.enforce(r.decision, r.evidence_store, retrieved_without_c05, contract.load_index())
    assert out.status == StageStatus.citation_invalid


def test_arbiter_is_blind_to_raw_files(tmp_path):
    case = DEV["CLM-SYN-003"]
    claim = case.claim.model_copy(deep=True)
    for att in claim.attachments:
        shutil.copy(case.claim.resolve(att), tmp_path / Path(att.path).name)
        att.path = Path(att.path).name
    claim.base_dir = str(tmp_path)
    first = orchestrator.run(claim, case.policy)
    shutil.rmtree(tmp_path)
    again = arbiter.decide(first.evidence_store, first.retrieved_clauses)
    assert (again.decision, again.route, again.citations) == (
        first.decision.decision, first.decision.route, first.decision.citations)


def test_evidence_store_matches_published_json_schema():
    schema = json.loads((loader.ROOT / "contracts" / "evidence-store.schema.json").read_text())
    store = run(DEV["CLM-SYN-001"]).evidence_store
    data = store.model_dump(mode="json")
    for key in schema["required"]:
        assert key in data
    for ev in data["evidences"]:
        for key in schema["properties"]["evidences"]["items"]["required"]:
            assert key in ev
    EvidenceStore.model_validate(data)  # pydantic enforces pattern/enum/range


def test_rag_retrieves_required_clauses():
    for case in DEV.values():
        r = run(case)
        assert set(case.required_citations) <= {c.clause_id for c in r.retrieved_clauses}
