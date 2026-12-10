# VeriClaim - team prototype

Target level: **intermediate**. It covers two modalities plus the claim form, an EvidenceStore, contract RAG with verified citations, an explainable fraud score and human review. It also includes three elements of the advanced level: parallel orchestration, an arbiter blind to raw files, and a demo review portal.

## Setup and usage

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Automated tests (4 reference cases + perturbations + traceability)
.venv/bin/python -m pytest -q

# Evaluation bench -> results/
.venv/bin/python -m eval.run_eval

# Web demo -> http://127.0.0.1:8000
.venv/bin/uvicorn api.app:app --reload
```

The default pipeline needs no API key, cloud service or model download. Requires Python 3.11 or newer.

### Optional: local LLM arbiter (Ollama)

```bash
# 1. Install Ollama (https://ollama.com). On macOS 13, use release v0.11.10:
#    newer builds require macOS 14, and v0.12.x crashes on the Metal GPU on macOS 13.
ollama serve                 # starts the local server on http://127.0.0.1:11434
ollama pull llama3.2:3b      # ~2 GB, once

# 2. Compare both arbiters on all cases -> results/arbiter-comparison.md
.venv/bin/python -m eval.compare_arbiters

# 3. In the web demo, pick "LLM (local)" in the Arbiter selector.
```

Model and host can be changed with `LLM_MODEL` (or `VERICLAIM_LLM_MODEL`) and `OLLAMA_HOST`. If Ollama is not running, the pipeline falls back to the rule-based arbiter and says so in the trace.

## Architecture

```text
Claim (form + images + repair estimate)
  -> validation            missing / unsupported files -> invalid_input
  -> classification        motor domain (rules)
  -> specialists in parallel (ThreadPoolExecutor)
       form_agent          claim form fields
       policy_agent        coverage, effective dates, deductible
       image_agent         damage zone + severity (synthetic SVGs; pluggable vision backend)
       document_agent      amount, date, zone from the estimate (text; PDF if pypdf is installed)
  -> EvidenceStore         Pydantic schema = contracts/evidence-store.schema.json
  -> audit                 consistency + fraud signals (reads only the EvidenceStore)
  -> contract_rag          BM25 over contract clauses, split by section
  -> blind arbiter         contract rules; receives EvidenceStore + retrieved clauses only
  -> validator             rejects any citation that does not exist -> citation_invalid
  -> letter                draft letter from the validated decision
```

| File | Role |
| --- | --- |
| [vericlaim/models.py](vericlaim/models.py) | Pydantic schemas (input, EvidenceStore, decision, error states) |
| [vericlaim/orchestrator.py](vericlaim/orchestrator.py) | Deterministic coordinator, errors, latencies |
| [vericlaim/agents/](vericlaim/agents/) | Form, policy, image and document specialists |
| [vericlaim/audit.py](vericlaim/audit.py) | Consistency auditor and fraud aggregator |
| [vericlaim/contract.py](vericlaim/contract.py) | Clause index and BM25 retrieval |
| [vericlaim/arbiter.py](vericlaim/arbiter.py) | Blind arbiter with cited reasoning |
| [vericlaim/citations.py](vericlaim/citations.py) | Citation validator |
| [vericlaim/llm_arbiter.py](vericlaim/llm_arbiter.py) | Optional LLM arbiter: prompt, guardrails, retry, fallback |
| [vericlaim/scope.py](vericlaim/scope.py) | Deterministic contract-scope check (`ev-contract-scope`) |
| [vericlaim/perturb.py](vericlaim/perturb.py) | Perturbation generator (test split) |
| [eval/run_eval.py](eval/run_eval.py) | Evaluation bench and metrics |
| [eval/compare_arbiters.py](eval/compare_arbiters.py) | Rules vs LLM arbiter comparison |
| [api/app.py](api/app.py), [web/index.html](web/index.html) | FastAPI API and demo page |

## Decision rules (arbiter)

Applied in this order. Each rule cites its sources.

1. The claim cannot be evaluated (unknown policy, invalid date) -> human review (C-03).
2. The event is excluded (`mechanical_failure`) -> not covered (C-02). The coverage was not purchased, or the incident falls outside the policy period -> not covered (C-01).
3. Required evidence is missing or unusable (estimate, photo showing the damage, description) -> human review, no coverage conclusion (C-03).
4. Material contradiction (estimate dated before the incident, or declared amount differing from the estimate by a factor > 2), or score >= 0.50 -> fraud review (C-01, C-04).
5. Weak signal, or score >= 0.30 -> human review (C-04).
6. Otherwise covered: eligible amount = estimate - deductible (C-01, C-05).

An exclusion takes precedence over fraud review. When nothing would be paid, the signals are kept for information but do not block the decision.

## Fraud score

The score combines explainable signals with a noisy-OR: `score = 1 - (1 - 0.05) * prod(1 - weight)`. Each signal cites the `evidence_id`s it relies on.

| Signal | Weight | Material (C-04) |
| --- | ---: | :---: |
| `estimate_predates_incident` - estimate dated before the incident | 0.35 | yes |
| `amount_mismatch_major` - declared vs estimate gap > x2 | 0.30 | yes |
| `amount_mismatch_minor` - gap between x1.3 and x2 | 0.10 | |
| `severity_mismatch` - declared vs observed severity | 0.15 | |
| `declared_damage_not_visible` - declared area intact on photo | 0.15 | |
| `image_estimate_zone_mismatch` - estimate zone not in photos | 0.15 | |
| `estimate_unrelated_to_declared_event` - estimate unrelated to the event | 0.10 | |
| `incident_soon_after_policy_start` - incident < 30 days after policy start | 0.10 | |

Thresholds: 0.30 sends a claim to human review, 0.50 to fraud review. A high score is **never** proof of fraud: it only routes the claim to a human. When evidence is missing, the score is marked unreliable (`fraud_risk = unknown`). The weights are set by hand, not learned: no labelled fraud dataset was used.

## Results

Numbers produced by `python -m eval.run_eval` (details in [results/eval-report.md](results/eval-report.md) and [results/metrics.json](results/metrics.json)):

| Metric | Dev (4 cases) | Perturbations (17 cases) |
| --- | ---: | ---: |
| Decision accuracy | 100 % | 100 % |
| Routing accuracy | 100 % | 100 % |
| Required clauses cited | 100 % | 100 % |
| RAG recall of required clauses | 100 % | 100 % |
| Decisions with an invalid citation | 0 % | 0 % |
| Human / fraud review rate | 50 % | 76.5 % |
| Fraud review precision / recall | 1.0 / 1.0 | 1.0 / 1.0 (2 positives) |
| Mean / p95 latency per claim | ~1.5 / ~4 ms | ~1.1 / ~1.4 ms |

Additional checks:
- extraction on `data/sample-claim`: 100 % of expected fields (date, amount, zone and severity of the 3 images);
- blind arbiter: 21/21 decisions identical after deleting the raw files;
- citation injection: 42/42 tampered decisions (`ev-invented-proof`, `C-99`) rejected.

**How to read these numbers.** The same team wrote both the rules and the perturbation labels, from the contract. So 100 % measures how consistent the system is with its own specification, not how it performs on real claims. The set is small (21 cases, 2 fraud positives), so fraud precision and recall are not statistically meaningful. A real hidden reference set, labelled by a third party, is still needed.

## Error states

| State | Tested example |
| --- | --- |
| `invalid_input` | unknown policy (PRT-06), no attachments (PRT-07), .docx (PRT-08), invalid date (PRT-17) |
| `low_quality` | corrupted photo (PRT-02), binary document (PRT-12) |
| `extraction_failed` | PDF without reader (PRT-09), photo without vision model (PRT-10), estimate without amount (PRT-11) |
| `citation_invalid` | injection tests; clause cited but not retrieved |
| `needs_human_review` | any non-automatic decision |

The pipeline always runs to the end. An agent failure becomes a visible state in `stages` and in `evidence_store.stage_errors`.

## LLM arbiter: rules vs LLM

[vericlaim/llm_arbiter.py](vericlaim/llm_arbiter.py) is an optional second arbiter backed by a local model (Ollama, `llama3.2:3b`, temperature 0). The design is "the LLM proposes, the code verifies":

- **Blind input**: the prompt contains only the EvidenceStore and the retrieved clauses (a test checks that no file content or path reaches it).
- **Constrained output**: JSON schema with three ordered checks (out of scope? evidence missing? material contradiction?), then decision, route and cited reasoning.
- **Code computes the money**: the eligible amount is estimate minus deductible, computed in Python, never by the model.
- **Two verifications on every answer**: the citation validator (ids must exist and clauses must have been retrieved), and contract guardrails derived from the clauses and the EvidenceStore facts (for example: a material contradiction must go to fraud review citing C-04; an excluded event must be `not_covered`).
- **Retry, then fallback**: a rejected answer is retried once with the errors fed back. If it fails again, or if the model is unavailable, the rule-based arbiter decides, and the trace says so (`arbiter: "rules (fallback from llm)"`).

Results of `python -m eval.compare_arbiters` on the 21 cases ([results/arbiter-comparison.md](results/arbiter-comparison.md)):

| Metric | Rules | LLM (llama3.2:3b) |
| --- | ---: | ---: |
| Final accuracy (decision + route + required clauses) | 100 % | 100 % |
| LLM first answer fully correct | - | 0 % |
| LLM first answer with correct decision and route | - | 14 % (3/21) |
| Accepted after one retry | - | 48 % |
| Fell back to rules | - | 52 % |
| Final decisions with invalid citation | 0 % | 0 % |
| Mean latency per claim | 13 ms | 40.5 s (p95 63 s) |

44 LLM answers were rejected: 28 broke a contract guardrail, 16 cited an id that does not exist (for example `FRAUD SIGNALS` or `C-01 (Collision damage)`). The model is strongly biased towards `not_covered / automatic` (14 of 21 first answers).

**Conclusion.** A 3B local model is not reliable enough to decide claims on its own, but no unverified answer ever reached the output: the final accuracy stays at 100 % because every LLM answer is checked against the contract and the EvidenceStore. The rule-based arbiter remains the default path; the LLM path demonstrates the verification layer and gives a measured baseline for testing larger models. Latency was measured on an 8 GB M2 under heavy memory pressure (about 10 GB of swap in use), which slows generation roughly 3x.

## Deterministic vs probabilistic

The default pipeline is fully deterministic: rule-based extraction, BM25 and rule-based decisions. The only probabilistic component is the optional LLM arbiter, and it is fenced in by deterministic checks (validator, guardrails, fallback). Planned extension points:
- `image_agent.register_vision_backend()` for a detector trained on VehiDE or CarDD (real photos);
- a larger LLM (e.g. 8B or a hosted model) in the same arbiter slot, measured with `eval.compare_arbiters`;
- an LLM to write the letter or explanation, behind the same citation validator.

## Known limitations

- **Images**: only the synthetic SVG illustrations are analyzed (reading their labels and the red damage marker). Real photos are cleanly rejected (`extraction_failed`) until a vision model is plugged in.
- **PDF**: read only if `pypdf` is installed (optional dependency, not installed); no OCR.
- **Audio**: not handled.
- **Estimate extraction**: regular expressions fitted to the synthetic format (which is in French); another estimate format gives `extraction_failed`.
- **RAG**: BM25 over 5 English clauses; no dense encoder or reranker, and no handling of cross-references or endorsements.
- **Citation support**: the validator checks that evidence and clauses exist, but does not automatically check that the text supports the statement (manual check).
- **Fraud**: hand-set, uncalibrated weights; no claim history.
- **Possible false positives**: an estimate dated before the incident may be a date typo; a photo that does not show the declared area may simply be badly framed. That is why these cases go to review and are never declined automatically.

## Cost and latency

No paid calls: marginal cost is about 0 EUR per claim. Rule-based path: about 1-15 ms per claim on a laptop. Local LLM arbiter: about 40 s per claim (p95 63 s) on an 8 GB M2 under memory pressure, still 0 EUR. The `latency_ms` field of each stage records where the time goes.

## Defense questions

- **Deterministic or probabilistic?** The default path is deterministic. The optional LLM arbiter is the only probabilistic part, and every answer it gives is verified by deterministic code before it can be used.
- **Why not let the LLM decide?** We measured it: the 3B model's first answer was fully correct 0 times in 21, and it invented citations 16 times. The validator and guardrails rejected all of them.
- **How is the arbiter kept away from raw files?** `arbiter.decide(store, clauses)` receives no file path. A test deletes the files and re-runs the arbiter (`test_arbiter_is_blind_to_raw_files`).
- **How is an invented citation detected?** `citations.validate`: every `evidence_id` must exist in the EvidenceStore, and every clause must exist in the contract and in the retrieved clauses. Otherwise the decision becomes `citation_invalid` and goes to human review.
- **Which cases must go to a human?** Missing or unreadable evidence, unknown policy, material contradiction, weak signal, invalid citation.
- **What is not measured?** Performance on real photos and estimates, semantic support of citations, and calibration of the fraud score.

## Data and licenses

Only the synthetic data in the repository (`data/sample-claim`, `data/synthetic-dataset`). VehiDE (Apache 2.0) and CarDD (license form) are not used in this version. No personal data and no secrets.
