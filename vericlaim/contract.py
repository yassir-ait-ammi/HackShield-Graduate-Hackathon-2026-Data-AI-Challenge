"""Contract reasoner: section-aware clause index + BM25 retrieval.

The contract is split on its clause headings (never mid-clause), indexed with
BM25, and queried with templates built from the EvidenceStore situation. The
arbiter may only cite clauses that this step actually retrieved.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from rank_bm25 import BM25Okapi

from .loader import CONTRACT_PATH
from .models import Clause, EvidenceStore, RetrievedClause
from .text_utils import normalize

STOPWORDS = {
    "the", "a", "an", "of", "is", "are", "and", "or", "to", "in", "when", "by",
    "it", "its", "be", "not", "does", "from", "with", "without", "between", "for",
    "this", "that", "on", "at", "le", "la", "les", "de", "du", "des", "et",
}

CLAUSE_HEADING = re.compile(r"^##\s+Clause\s+(?P<id>C-\d+)\s*-\s*(?P<title>.+)$", re.MULTILINE)


def tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", normalize(text))
    out = []
    for t in tokens:
        if t in STOPWORDS:
            continue
        if len(t) > 4 and t.endswith("s"):
            t = t[:-1]
        out.append(t)
    return out


def parse_contract(text: str) -> list[Clause]:
    matches = list(CLAUSE_HEADING.finditer(text))
    clauses = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end():end].strip()
        clauses.append(Clause(clause_id=m.group("id"), title=m.group("title").strip(), text=body))
    return clauses


class ContractIndex:
    def __init__(self, clauses: list[Clause]):
        if not clauses:
            raise ValueError("contract contains no clauses")
        self.clauses = clauses
        self.by_id = {c.clause_id: c for c in clauses}
        self._bm25 = BM25Okapi([tokenize(f"{c.title} {c.text}") for c in clauses])

    def search(self, query: str, k: int = 2) -> list[RetrievedClause]:
        scores = self._bm25.get_scores(tokenize(query))
        ranked = sorted(zip(self.clauses, scores), key=lambda x: x[1], reverse=True)
        return [
            RetrievedClause(clause_id=c.clause_id, title=c.title, text=c.text, score=round(float(s), 3), query=query)
            for c, s in ranked[:k]
            if s > 0
        ]


@lru_cache(maxsize=4)
def load_index(path: Path = CONTRACT_PATH) -> ContractIndex:
    return ContractIndex(parse_contract(path.read_text(encoding="utf-8")))


def build_queries(store: EvidenceStore) -> list[str]:
    """Templates driven by the situation described in the EvidenceStore."""
    type_ev = store.get("ev-form-incident-type")
    incident_type = (type_ev.attributes.get("incident_type") if type_ev else "") or "incident"
    incident_words = incident_type.replace("_", " ")
    queries = [f"{incident_words} damage covered policy effective dates"]
    if store.consistency.missing_evidence or store.stage_errors:
        queries.append("missing evidence description damage requires human review")
    if store.consistency.contradictions or store.fraud.details:
        queries.append("material contradictions declared date repair estimate fraud review")
    queries.append("covered claim accepted deductible subtracted eligible repair amount")
    return queries


def retrieve(store: EvidenceStore, index: ContractIndex | None = None, k: int = 2) -> list[RetrievedClause]:
    index = index or load_index()
    best: dict[str, RetrievedClause] = {}
    for q in build_queries(store):
        for hit in index.search(q, k=k):
            if hit.clause_id not in best or hit.score > best[hit.clause_id].score:
                best[hit.clause_id] = hit
    return sorted(best.values(), key=lambda h: h.clause_id)
