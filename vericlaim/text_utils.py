"""Small text helpers shared by the specialists (accents, slugs, zones)."""

from __future__ import annotations

import re
import unicodedata

# Known vehicle zones (French, as used in the synthetic data), most specific first.
ZONES = [
    "portiere avant gauche",
    "portiere avant droite",
    "portiere arriere gauche",
    "portiere arriere droite",
    "aile avant gauche",
    "aile avant droite",
    "aile arriere gauche",
    "aile arriere droite",
    "pare-chocs avant",
    "pare-chocs arriere",
    "capot",
    "coffre",
    "pare-brise",
    "arriere",
    "avant",
]

# Coarse area used to compare what was declared with what was observed.
AREA_KEYWORDS = {
    "side": ["lateral", "side", "portiere", "door", "aile", "flanc", "gauche", "droite"],
    "front": ["front", "avant", "pare-chocs avant", "capot", "frontal", "bonnet"],
    "rear": ["rear", "arriere", "coffre", "trunk", "back"],
    "engine": ["engine", "moteur", "mechanical", "mecanique", "gearbox", "boite"],
}

SEVERITY_KEYWORDS = {
    "major": ["major", "majeur", "important", "severe", "grave", "total", "lourd"],
    "minor": ["low speed", "minor", "leger", "rayure", "scratch", "petit"],
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text.lower()).strip()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize(text)).strip("-") or "x"


def find_zone(text: str) -> str | None:
    t = normalize(text)
    for zone in ZONES:
        if zone in t:
            return zone
    return None


def area_of(text: str) -> str | None:
    """Coarse area (side/front/rear/engine) of a free text or zone name.

    A specific side zone ("portiere avant gauche") is checked before the
    generic "avant" so that a front-left door counts as side damage.
    """
    t = normalize(text)
    for area in ("engine", "side", "rear", "front"):
        if any(k in t for k in AREA_KEYWORDS[area]):
            return area
    return None


def declared_severity(text: str) -> str | None:
    t = normalize(text)
    for level, words in SEVERITY_KEYWORDS.items():
        if any(w in t for w in words):
            return level
    return None
