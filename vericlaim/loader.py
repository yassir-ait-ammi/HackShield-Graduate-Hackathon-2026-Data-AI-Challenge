"""Load the synthetic claims, policies and contract shipped in data/."""

from __future__ import annotations

import json
from pathlib import Path

from .models import Attachment, ClaimInput, Incident, Policy

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SYNTHETIC = DATA / "synthetic-dataset"
CONTRACT_PATH = SYNTHETIC / "contracts" / "auto-policy-synthetic.md"

IMAGE_EXT = {".svg", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
PDF_EXT = {".pdf"}
TEXT_EXT = {".txt", ".md"}


def guess_type(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in PDF_EXT:
        return "pdf"
    if ext in TEXT_EXT:
        return "text"
    return "unknown"


def load_policies(path: Path = SYNTHETIC / "policies.json") -> dict[str, Policy]:
    return {p["policy_id"]: Policy(**p) for p in json.loads(path.read_text())}


def load_synthetic_claims(path: Path = SYNTHETIC / "claims.json") -> list[ClaimInput]:
    claims = []
    for raw in json.loads(path.read_text()):
        claims.append(claim_from_dict(raw, base_dir=path.parent))
    return claims


def claim_from_dict(raw: dict, base_dir: Path | str) -> ClaimInput:
    """Build a ClaimInput from the synthetic-dataset format."""
    attachments = []
    for item in raw.get("attachments", []):
        if isinstance(item, str):
            attachments.append(Attachment(path=item, type=guess_type(item)))
        else:
            attachments.append(Attachment(path=item["path"], type=guess_type(item["path"])))
    return ClaimInput(
        claim_id=raw["claim_id"],
        policy_id=raw["policy_id"],
        incident=Incident(**raw["incident"]),
        estimated_amount_eur=raw.get("estimated_amount_eur"),
        attachments=attachments,
        reported_by=raw.get("reported_by"),
        declared_at=raw.get("declared_at"),
        base_dir=str(base_dir),
    )


def load_sample_claim(folder: Path = DATA / "sample-claim") -> tuple[ClaimInput, Policy]:
    """Map data/sample-claim/claim.json (a different format) to ClaimInput.

    Assumptions, documented: the sample form has no incident type, so it is
    derived from the declared coverage ("dommages collision" -> collision), and
    the policy has no effective dates, so the period check is reported as
    unverifiable with lower confidence.
    """
    raw = json.loads((folder / "claim.json").read_text())
    coverage = raw["policy"]["coverage"]
    incident_type = "collision" if "collision" in coverage.lower() else "unknown"
    claim = ClaimInput(
        claim_id=raw["claim_id"],
        policy_id=raw["policy"]["policy_id"],
        incident=Incident(
            date=raw["incident"]["date"],
            type=incident_type,
            description=raw["incident"]["description"],
        ),
        estimated_amount_eur=raw["incident"].get("estimated_amount_eur"),
        attachments=[
            Attachment(path=a["path"], type=guess_type(a["path"])) for a in raw["attachments"]
        ],
        declared_at=raw.get("declared_at"),
        base_dir=str(folder),
    )
    policy = Policy(
        policy_id=raw["policy"]["policy_id"],
        coverage=["collision_damage"] if incident_type == "collision" else [],
        deductible_eur=raw["policy"]["deductible_eur"],
    )
    return claim, policy


def load_expected_results(path: Path = SYNTHETIC / "expected-results.json") -> dict[str, dict]:
    return {r["claim_id"]: r for r in json.loads(path.read_text())}
