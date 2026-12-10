# Rule-based arbiter vs LLM arbiter

Model: `llama3.2:3b` via Ollama, local, temperature 0. 21 cases (4 dev + perturbations). Cost: 0 EUR.

The LLM receives only the EvidenceStore and retrieved clauses. Each answer is checked by the citation
validator and the contract guardrails; a rejected answer is retried once with the errors, then the
rule-based arbiter decides (fallback).

| Metric | Rules | LLM |
| --- | ---: | ---: |
| Final accuracy (decision + route + required clauses) | 100.0 % | 100.0 % |
| Raw first-attempt accuracy (before any check) | - | 0.0 % |
| Accepted on first try | - | 0.0 % |
| Accepted after one retry | - | 47.6 % |
| Fell back to rules | - | 52.4 % |
| Final decisions with invalid citation | 0.0 % | 0.0 % |
| Mean latency per claim | 13.3 ms | 40.5 s (p95 63.4 s) |

Rejected LLM answers by reason: {'guardrail': 28, 'citation': 16}. Agreement rules vs final LLM path: 100.0 %.

| Case | Expected | Rules | LLM first attempt | LLM final (path) |
| --- | --- | --- | --- | --- |
| CLM-SYN-001 Published development case | covered / automatic | covered / automatic ok | not_covered / automatic **miss** | covered / automatic (rules (fallback from llm), 2 att) |
| CLM-SYN-002 Published development case | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (llm:llama3.2:3b, 2 att) |
| CLM-SYN-003 Published development case | undetermined / fraud_review | undetermined / fraud_review ok | undetermined / human_review **miss** | undetermined / fraud_review (rules (fallback from llm), 2 att) |
| CLM-SYN-004 Published development case | not_covered / automatic | not_covered / automatic ok | undetermined / human_review **miss** | not_covered / automatic (llm:llama3.2:3b, 2 att) |
| PRT-01 Repair estimate removed | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (llm:llama3.2:3b, 2 att) |
| PRT-02 Corrupted photo instead of the damage photo | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (rules (fallback from llm), 2 att) |
| PRT-03 Incident date shifted after the estimate date | undetermined / fraud_review | undetermined / fraud_review ok | undetermined / human_review **miss** | undetermined / fraud_review (rules (fallback from llm), 2 att) |
| PRT-04 Declared amount inflated (x3) | undetermined / fraud_review | undetermined / fraud_review ok | undetermined / human_review **miss** | undetermined / fraud_review (rules (fallback from llm), 2 att) |
| PRT-05 Incident outside the policy period | not_covered / automatic | not_covered / automatic ok | not_covered / automatic **miss** | not_covered / automatic (llm:llama3.2:3b, 2 att) |
| PRT-06 Unknown policy | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (rules (fallback from llm), 2 att) |
| PRT-07 No attachments | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (llm:llama3.2:3b, 2 att) |
| PRT-08 Unsupported attachment (.docx) | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (llm:llama3.2:3b, 2 att) |
| PRT-09 Scanned PDF estimate, unreadable without PDF reader/OCR | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (rules (fallback from llm), 2 att) |
| PRT-10 Real photo with no vision model configured | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (rules (fallback from llm), 2 att) |
| PRT-11 Estimate without amount (partial extraction) | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (llm:llama3.2:3b, 2 att) |
| PRT-12 Unreadable document (binary) | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (llm:llama3.2:3b, 2 att) |
| PRT-13 Collision on a policy without collision coverage | not_covered / automatic | not_covered / automatic ok | not_covered / automatic **miss** | not_covered / automatic (llm:llama3.2:3b, 2 att) |
| PRT-14 Case 003 with a consistent estimate (date and amount fixed) | covered / automatic | covered / automatic ok | not_covered / automatic **miss** | covered / automatic (rules (fallback from llm), 2 att) |
| PRT-15 Estimate for the front while the photo shows the side | undetermined / human_review | undetermined / human_review ok | undetermined / human_review **miss** | undetermined / human_review (rules (fallback from llm), 2 att) |
| PRT-16 Mechanical failure with bodywork photos | not_covered / automatic | not_covered / automatic ok | undetermined / human_review **miss** | not_covered / automatic (llm:llama3.2:3b, 2 att) |
| PRT-17 Invalid incident date | undetermined / human_review | undetermined / human_review ok | not_covered / automatic **miss** | undetermined / human_review (rules (fallback from llm), 2 att) |
