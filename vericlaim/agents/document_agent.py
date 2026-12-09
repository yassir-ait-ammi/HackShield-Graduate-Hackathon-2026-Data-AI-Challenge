"""Document specialist: extracts fields from repair estimates (text or PDF)."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from ..models import Evidence, StageReport, StageStatus
from ..text_utils import area_of, find_zone, normalize, slug

STAGE = "document_agent"
MAX_BYTES = 10 * 1024 * 1024

FIELDS = {
    "reference": r"r[ée]f[ée]rence\s*:\s*(?P<v>[^\n]+)",
    "amount": r"montant\s+total(?:\s+ttc)?\s*:\s*(?P<v>[\d\s.,]+)\s*(?:eur|€)",
    "date": r"date\s+du\s+devis\s*:\s*(?P<v>\d{4}-\d{2}-\d{2})",
    "zone": r"zone\s*:\s*(?P<v>[^\n]+)",
    "vehicle": r"v[ée]hicule\s*:\s*(?P<v>[^\n]+)",
}


def run(path: Path, source_name: str) -> tuple[list[Evidence], list[StageReport]]:
    if not path.exists():
        return [], [_report(StageStatus.invalid_input, "Document not found.", source_name)]
    size = path.stat().st_size
    if size == 0 or size > MAX_BYTES:
        return [], [_report(StageStatus.low_quality, f"Document empty or too large ({size} bytes).", source_name)]

    text, error = _read_text(path)
    if text is None:
        return [], [_report(StageStatus.extraction_failed, error, source_name)]
    return parse_estimate(text, source_name)


def _report(status: StageStatus, message: str, source: str) -> StageReport:
    return StageReport(stage=STAGE, status=status, message=message, source_ref=source)


def _read_text(path: Path) -> tuple[str | None, str]:
    if path.suffix.lower() == ".pdf":
        try:
            from pypdf import PdfReader  # optional dependency
        except ImportError:
            return None, "PDF reading unavailable: the optional 'pypdf' package is not installed."
        try:
            reader = PdfReader(str(path))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            return None, f"Unreadable PDF: {exc}"
        if not text.strip():
            return None, "PDF has no extractable text (scan without OCR?)."
        return text, ""
    try:
        return path.read_text(encoding="utf-8"), ""
    except UnicodeDecodeError:
        return None, "Unreadable document (non-text encoding)."


def parse_estimate(text: str, source_name: str) -> tuple[list[Evidence], list[StageReport]]:
    values = {}
    for name, pattern in FIELDS.items():
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            values[name] = m.group("v").strip()

    prefix = f"ev-doc-{slug(Path(source_name).stem)}"
    ref = Path(source_name).name
    evidences: list[Evidence] = []
    reports: list[StageReport] = []

    if "amount" in values:
        raw = values["amount"].replace(" ", "").replace(",", ".")
        try:
            amount = float(raw)
            evidences.append(
                Evidence(
                    evidence_id=f"{prefix}-amount",
                    source_type="pdf",
                    source_ref=f"{ref}#Montant total TTC",
                    claim=f"The repair estimate states a total of {amount:g} EUR incl. VAT.",
                    confidence=0.99,
                    attributes={"field": "estimate_amount", "amount_eur": amount, "document": ref},
                )
            )
        except ValueError:
            pass

    if "date" in values:
        try:
            d = date.fromisoformat(values["date"])
            evidences.append(
                Evidence(
                    evidence_id=f"{prefix}-date",
                    source_type="pdf",
                    source_ref=f"{ref}#Date du devis",
                    claim=f"The estimate is dated {d.isoformat()}.",
                    confidence=0.99,
                    attributes={"field": "estimate_date", "estimate_date": d.isoformat(), "document": ref},
                )
            )
        except ValueError:
            pass

    if "zone" in values:
        zone_text = values["zone"]
        evidences.append(
            Evidence(
                evidence_id=f"{prefix}-zone",
                source_type="pdf",
                source_ref=f"{ref}#Zone",
                claim=f"The estimate covers the zone: {zone_text}.",
                confidence=0.95,
                attributes={
                    "field": "estimate_zone",
                    "zone_text": zone_text,
                    "zone": find_zone(zone_text),
                    "area": area_of(zone_text),
                    "document": ref,
                },
            )
        )

    if not any(e.attributes.get("field") == "estimate_amount" for e in evidences):
        status = StageStatus.extraction_failed if evidences else StageStatus.low_quality
        reports.append(
            _report(status, "Total amount not found in the document (partial extraction).", source_name)
        )
    else:
        reports.append(_report(StageStatus.ok, f"{len(evidences)} field(s) extracted from the estimate.", source_name))

    if "reference" in values and evidences:
        evidences[0].attributes["reference"] = values["reference"]
    # Guard against documents that are not repair estimates at all.
    if evidences and "devis" not in normalize(text):
        for e in evidences:
            e.confidence = min(e.confidence, 0.6)
    return evidences, reports
