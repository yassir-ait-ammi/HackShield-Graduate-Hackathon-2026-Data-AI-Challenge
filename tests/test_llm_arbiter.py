"""LLM arbiter tests with a fake model client: no Ollama needed.

They check the safety net, not the model: blindness of the prompt, rejection
of invented citations and contract violations, retry with feedback, and
fallback to the rule-based arbiter.
"""

from __future__ import annotations

import json

from vericlaim import llm_arbiter, orchestrator, perturb

DEV = {c.case_id: c for c in perturb.dev_cases()}


def answer(decision, route, steps, **checks):
    return json.dumps({
        "check_1_excluded_or_out_of_scope": checks.get("c1", False),
        "check_2_evidence_missing_or_unusable": checks.get("c2", False),
        "check_3_material_contradiction": checks.get("c3", False),
        "decision": decision, "route": route,
        "reasoning": [{"statement": s, "citations": c} for s, c in steps],
        "explanation": "test", "confidence": 0.8,
    })


class FakeClient:
    """Returns scripted answers in order and records the prompts it received."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, system, user, schema):
        self.prompts.append(user)
        return self.answers.pop(0)


GOOD_001 = answer("covered", "automatic", [
    ("Collision within the policy period and covered.", ["ev-contract-scope", "C-01"]),
    ("Estimate amount minus deductible.", ["ev-doc-repair-estimate-amount", "ev-policy-deductible", "C-05"]),
])


def run(case_id, client):
    case = DEV[case_id]
    return orchestrator.run(case.claim, case.policy, arbiter_mode="llm", llm_client=client)


def test_valid_llm_answer_is_accepted_and_amount_is_computed_by_code():
    d = run("CLM-SYN-001", FakeClient(GOOD_001)).decision
    assert d.arbiter.startswith("llm:") and d.attempts == 1
    assert (d.decision, d.route) == ("covered", "automatic")
    assert d.eligible_amount_eur == 1550  # computed by code, not by the model


def test_prompt_contains_no_raw_file_content_or_path():
    client = FakeClient(GOOD_001)
    run("CLM-SYN-001", client)
    prompt = client.prompts[0]
    assert "ev-doc-repair-estimate-amount" in prompt  # evidence is there
    for raw in ("<svg", "DOCUMENT SYNTHETIQUE", "sample-claim", ".svg", ".txt"):
        assert raw not in prompt


def test_invented_citation_is_rejected_then_retried_with_feedback():
    bad = answer("covered", "automatic", [("Looks fine.", ["ev-invented", "C-01", "C-05"])])
    client = FakeClient(bad, GOOD_001)
    d = run("CLM-SYN-001", client).decision
    assert d.arbiter.startswith("llm:") and d.attempts == 2
    assert "ev-invented" in client.prompts[1]  # the error was fed back
    assert d.llm_trace[0]["kinds"] == ["citation"]


def test_contract_guardrail_blocks_covering_a_suspicious_claim():
    # Valid ids, but covering CLM-SYN-003 ignores its material contradictions.
    wrong = answer("covered", "automatic", [("Covered.", ["ev-contract-scope", "C-01", "C-05"])])
    d = run("CLM-SYN-003", FakeClient(wrong, wrong)).decision
    assert d.arbiter == "rules (fallback from llm)"
    assert (d.decision, d.route) == ("undetermined", "fraud_review")
    assert all("guardrail" in t["kinds"] for t in d.llm_trace)


def test_guardrail_enforces_exclusion():
    wrong = answer("undetermined", "human_review", [("Photo missing.", ["C-03"])])
    d = run("CLM-SYN-004", FakeClient(wrong, wrong)).decision
    assert (d.decision, d.route) == ("not_covered", "automatic")
    assert d.arbiter == "rules (fallback from llm)"


def test_invalid_json_falls_back_to_rules():
    d = run("CLM-SYN-002", FakeClient("not json", "{}")).decision
    assert d.arbiter == "rules (fallback from llm)"
    assert (d.decision, d.route) == ("undetermined", "human_review")


def test_model_unavailable_falls_back_to_rules():
    def down(system, user, schema):
        raise llm_arbiter.LLMUnavailable("connection refused")

    d = run("CLM-SYN-001", down).decision
    assert d.arbiter == "rules (fallback from llm)"
    assert d.decision == "covered"
    assert any("unavailable" in n for n in d.notes)
