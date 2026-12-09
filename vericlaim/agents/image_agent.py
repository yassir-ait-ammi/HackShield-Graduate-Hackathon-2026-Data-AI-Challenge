"""Damage-image specialist.

Two backends:
- SVG reader for the synthetic illustrations in data/ (reads the embedded
  title/description/labels and the red damage marker, measures its area);
- a pluggable vision backend for real photos (e.g. a detector trained on
  VehiDE). None is configured by default, so raster photos are reported as
  `extraction_failed` instead of being guessed.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

from ..models import Evidence, StageReport, StageStatus
from ..text_utils import area_of, find_zone, normalize, slug

STAGE = "image_agent"
MAX_BYTES = 15 * 1024 * 1024

# Signature: (path) -> dict(zone=str|None, severity=str, confidence=float)
VisionBackend = Callable[[Path], dict]
_vision_backend: VisionBackend | None = None


def register_vision_backend(backend: VisionBackend | None) -> None:
    global _vision_backend
    _vision_backend = backend


NO_DAMAGE_PATTERNS = ["aucun dommage", "sans dommage", "intact", "no damage"]
DAMAGE_COLORS = {"#dc4b4b", "#a82222", "#ff0000", "red"}

RASTER_MAGIC = {
    b"\x89PNG": "png",
    b"\xff\xd8\xff": "jpeg",
    b"GIF8": "gif",
    b"RIFF": "webp",
    b"BM": "bmp",
}


def run(path: Path, source_name: str) -> tuple[list[Evidence], list[StageReport]]:
    ev_id = f"ev-image-{slug(Path(source_name).stem)}"
    if not path.exists():
        return [], [_report(StageStatus.invalid_input, "Fichier image introuvable.", source_name)]
    size = path.stat().st_size
    if size == 0 or size > MAX_BYTES:
        return [], [_report(StageStatus.low_quality, f"Image vide ou trop volumineuse ({size} octets).", source_name)]

    if path.suffix.lower() == ".svg":
        return _read_svg(path, source_name, ev_id)
    return _read_raster(path, source_name, ev_id)


def _report(status: StageStatus, message: str, source: str) -> StageReport:
    return StageReport(stage=STAGE, status=status, message=message, source_ref=source)


def _read_svg(path: Path, source_name: str, ev_id: str):
    try:
        root = ET.fromstring(path.read_bytes())
    except ET.ParseError as exc:
        return [], [_report(StageStatus.low_quality, f"Image SVG illisible: {exc}", source_name)]

    texts = [t.strip() for t in root.itertext() if t and t.strip()]
    text = " ".join(texts)
    if not text:
        return [], [_report(StageStatus.low_quality, "Image sans contenu exploitable.", source_name)]

    width = float(root.get("width", 0) or 0)
    height = float(root.get("height", 0) or 0)
    damage_area = 0.0
    for el in root.iter():
        fill = (el.get("fill") or "").lower()
        stroke = (el.get("stroke") or "").lower()
        if fill in DAMAGE_COLORS and stroke in DAMAGE_COLORS | {""}:
            damage_area += _bbox_area(el)

    says_no_damage = any(p in normalize(text) for p in NO_DAMAGE_PATTERNS)
    has_marker = damage_area > 0
    zone = find_zone(text)
    ratio = damage_area / (width * height) if width and height else 0.0

    if has_marker and not says_no_damage:
        severity = "minor" if ratio < 0.01 else "moderate" if ratio < 0.05 else "severe"
        claim = f"L'image montre un dommage ({severity}) sur la zone '{zone or 'non identifiee'}'."
        confidence = 0.9 if zone else 0.7
    elif says_no_damage and not has_marker:
        severity = "none"
        claim = f"L'image ne montre pas de dommage notable sur la zone '{zone or 'non identifiee'}'."
        confidence = 0.88
    else:
        return [], [
            _report(
                StageStatus.low_quality,
                "Signaux contradictoires dans l'image (marqueur de dommage et mention 'sans dommage').",
                source_name,
            )
        ]

    evidence = Evidence(
        evidence_id=ev_id,
        source_type="image",
        source_ref=f"{source_name}#{slug(zone) if zone else 'full'}",
        claim=claim,
        confidence=confidence,
        attributes={
            "zone": zone,
            "area": area_of(zone) if zone else None,
            "severity": severity,
            "damage_area_ratio": round(ratio, 4),
            "backend": "svg-synthetic",
        },
    )
    return [evidence], [_report(StageStatus.ok, f"Image analysee ({severity}).", source_name)]


def _bbox_area(el: ET.Element) -> float:
    tag = el.tag.split("}")[-1]
    try:
        if tag == "rect":
            return float(el.get("width", 0)) * float(el.get("height", 0))
        if tag == "circle":
            r = float(el.get("r", 0))
            return 3.14159 * r * r
        if tag == "path":
            nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", el.get("d", ""))]
            xs, ys = nums[0::2], nums[1::2]
            if xs and ys:
                return (max(xs) - min(xs)) * (max(ys) - min(ys))
    except ValueError:
        return 0.0
    return 0.0


def _read_raster(path: Path, source_name: str, ev_id: str):
    head = path.read_bytes()[:12]
    fmt = next((name for magic, name in RASTER_MAGIC.items() if head.startswith(magic)), None)
    if fmt is None:
        return [], [_report(StageStatus.low_quality, "Fichier image corrompu ou format non reconnu.", source_name)]
    if _vision_backend is None:
        return [], [
            _report(
                StageStatus.extraction_failed,
                f"Photo {fmt} recue mais aucun modele de vision n'est configure.",
                source_name,
            )
        ]
    try:
        result = _vision_backend(path)
    except Exception as exc:  # backend failure must stay observable
        return [], [_report(StageStatus.extraction_failed, f"Echec du modele de vision: {exc}", source_name)]
    zone, severity = result.get("zone"), result.get("severity", "unknown")
    evidence = Evidence(
        evidence_id=ev_id,
        source_type="image",
        source_ref=f"{source_name}#{slug(zone) if zone else 'full'}",
        claim=f"Le modele de vision detecte un dommage ({severity}) sur '{zone or 'non identifiee'}'.",
        confidence=float(result.get("confidence", 0.5)),
        attributes={"zone": zone, "area": area_of(zone) if zone else None, "severity": severity, "backend": "vision"},
    )
    return [evidence], [_report(StageStatus.ok, "Photo analysee par le modele de vision.", source_name)]
