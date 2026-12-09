"""Synthetic perturbation generator (held-out test split).

Each perturbation starts from a development case, applies one controlled
change, and carries an expected outcome derived from the contract clauses,
written before running the pipeline. These cases were not used to design the
rules; they measure robustness to missing, unreadable, unsupported or
contradictory inputs.
"""

from __future__ import annotations

import copy
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .loader import SYNTHETIC, claim_from_dict, load_policies
from .models import ClaimInput, Policy

SAMPLE = SYNTHETIC.parent / "sample-claim"


@dataclass
class Case:
    case_id: str
    description: str
    claim: ClaimInput
    policy: Policy | None
    expected_decision: str
    expected_route: str
    required_citations: list[str]
    fraud_label: bool  # True if the case should go to fraud review
    tags: list[str] = field(default_factory=list)


def _raw_claims() -> dict[str, dict]:
    return {c["claim_id"]: c for c in json.loads((SYNTHETIC / "claims.json").read_text())}


def build(workdir: Path) -> list[Case]:
    """Create perturbed files under `workdir` and return the cases."""
    workdir.mkdir(parents=True, exist_ok=True)
    for name in ("damage-left-side.svg", "damage-front-bumper.svg", "damage-rear-view.svg", "repair-estimate.txt"):
        shutil.copy(SAMPLE / name, workdir / name)

    (workdir / "corrupted-photo.jpg").write_bytes(b"\x00\x01not-an-image" * 10)
    (workdir / "photo-real.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    (workdir / "scan-estimate.pdf").write_bytes(b"%PDF-1.4\n%fake scanned estimate\n")
    (workdir / "unreadable.txt").write_bytes(b"\xff\xfe\x00\x00binary\x00garbage")
    (workdir / "notes.docx").write_bytes(b"PK\x03\x04docx")
    (workdir / "estimate-no-amount.txt").write_text(
        "DOCUMENT SYNTHETIQUE - DEVIS DE REPARATION\nReference: DEV-009\nZone: portiere avant gauche\n"
        "Date du devis: 2026-11-18\n"
    )
    (workdir / "estimate-late.txt").write_text(
        "DOCUMENT SYNTHETIQUE - DEVIS DE REPARATION\nReference: DEV-010\nVehicule: modele fictif VC-01\n"
        "Zone: aile avant gauche et portiere avant gauche\nMontant total TTC: 1900 EUR\nDate du devis: 2026-11-26\n"
    )
    (workdir / "estimate-front.txt").write_text(
        "DOCUMENT SYNTHETIQUE - DEVIS DE REPARATION\nReference: DEV-011\nZone: pare-chocs avant\n"
        "Montant total TTC: 1700 EUR\nDate du devis: 2026-11-19\n"
    )

    raws = _raw_claims()
    policies = load_policies()
    base = raws["CLM-SYN-001"]
    left, est = "damage-left-side.svg", "repair-estimate.txt"

    def variant(case_id: str, src: dict | None = None, **changes) -> dict:
        raw = copy.deepcopy(src or base)
        raw["claim_id"] = case_id
        for key, value in changes.items():
            if key == "incident":
                raw["incident"].update(value)
            else:
                raw[key] = value
        return raw

    p1 = policies["POL-SYN-AUTO-001"]
    specs = [
        ("PRT-01", "Repair estimate removed", variant("PRT-01", attachments=[left]), p1,
         "undetermined", "human_review", ["C-03"], False, ["missing_file"]),
        ("PRT-02", "Corrupted photo instead of the damage photo", variant("PRT-02", attachments=["corrupted-photo.jpg", est]), p1,
         "undetermined", "human_review", ["C-03"], False, ["unreadable_file"]),
        ("PRT-03", "Incident date shifted after the estimate date",
         variant("PRT-03", incident={"date": "2026-11-25"}), p1,
         "undetermined", "fraud_review", ["C-01", "C-04"], True, ["date_shift", "contradiction"]),
        ("PRT-04", "Declared amount inflated (x3)", variant("PRT-04", estimated_amount_eur=6000), p1,
         "undetermined", "fraud_review", ["C-01", "C-04"], True, ["amount_inflation", "contradiction"]),
        ("PRT-05", "Incident outside the policy period",
         variant("PRT-05", incident={"date": "2025-12-20"}), p1,
         "not_covered", "automatic", ["C-01"], False, ["out_of_period"]),
        ("PRT-06", "Unknown policy", variant("PRT-06", policy_id="POL-UNKNOWN"), None,
         "undetermined", "human_review", ["C-03"], False, ["invalid_input"]),
        ("PRT-07", "No attachments", variant("PRT-07", attachments=[]), p1,
         "undetermined", "human_review", ["C-03"], False, ["missing_file"]),
        ("PRT-08", "Unsupported attachment (.docx)", variant("PRT-08", attachments=[left, est, "notes.docx"]), p1,
         "undetermined", "human_review", ["C-03"], False, ["unsupported_file"]),
        ("PRT-09", "Scanned PDF estimate, unreadable without PDF reader/OCR", variant("PRT-09", attachments=[left, "scan-estimate.pdf"]), p1,
         "undetermined", "human_review", ["C-03"], False, ["extraction_failed"]),
        ("PRT-10", "Real photo with no vision model configured", variant("PRT-10", attachments=["photo-real.png", est]), p1,
         "undetermined", "human_review", ["C-03"], False, ["model_unavailable"]),
        ("PRT-11", "Estimate without amount (partial extraction)", variant("PRT-11", attachments=[left, "estimate-no-amount.txt"]), p1,
         "undetermined", "human_review", ["C-03"], False, ["extraction_failed"]),
        ("PRT-12", "Unreadable document (binary)", variant("PRT-12", attachments=[left, "unreadable.txt"]), p1,
         "undetermined", "human_review", ["C-03"], False, ["unreadable_file"]),
        ("PRT-13", "Collision on a policy without collision coverage",
         variant("PRT-13", policy_id="POL-SYN-AUTO-004"), policies["POL-SYN-AUTO-004"],
         "not_covered", "automatic", ["C-01"], False, ["coverage_missing"]),
        ("PRT-14", "Case 003 with a consistent estimate (date and amount fixed)",
         variant("PRT-14", src=raws["CLM-SYN-003"], estimated_amount_eur=1900,
                 incident={"description": "Lateral impact on the left door overnight."},
                 attachments=[left, "estimate-late.txt"]),
         policies["POL-SYN-AUTO-003"], "covered", "automatic", ["C-01", "C-05"], False, ["clean_variant"]),
        ("PRT-15", "Estimate for the front while the photo shows the side",
         variant("PRT-15", attachments=[left, "estimate-front.txt"], estimated_amount_eur=1700,
                 incident={"description": "Impact while parking."}), p1,
         "undetermined", "human_review", ["C-04"], False, ["zone_mismatch"]),
        ("PRT-16", "Mechanical failure with bodywork photos",
         variant("PRT-16", src=raws["CLM-SYN-004"], attachments=[left, est]), policies["POL-SYN-AUTO-004"],
         "not_covered", "automatic", ["C-02"], False, ["exclusion"]),
        ("PRT-17", "Invalid incident date", variant("PRT-17", incident={"date": "2026-13-45"}), p1,
         "undetermined", "human_review", ["C-03"], False, ["invalid_input"]),
    ]

    cases = []
    for case_id, desc, raw, policy, dec, route, cites, fraud, tags in specs:
        # Dev-set attachments point to ../sample-claim; all files were copied into workdir.
        raw["attachments"] = [Path(a).name for a in raw["attachments"]]
        claim = claim_from_dict(raw, base_dir=workdir)
        cases.append(Case(case_id, desc, claim, policy, dec, route, cites, fraud, tags))
    return cases


def dev_cases() -> list[Case]:
    """The four public development cases, with their published labels."""
    from .loader import load_expected_results, load_synthetic_claims

    expected = load_expected_results()
    policies = load_policies()
    cases = []
    for claim in load_synthetic_claims():
        e = expected[claim.claim_id]
        cases.append(
            Case(
                claim.claim_id,
                "Published development case",
                claim,
                policies.get(claim.policy_id),
                e["coverage_decision"],
                e["route"],
                e["required_citations"],
                e["route"] == "fraud_review",
                ["dev"],
            )
        )
    return cases
