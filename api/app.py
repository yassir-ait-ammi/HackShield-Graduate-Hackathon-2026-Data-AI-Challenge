"""FastAPI server for the VeriClaim demo.

Run:  .venv/bin/uvicorn api.app:app --reload
Open: http://127.0.0.1:8000
"""

from __future__ import annotations

import re
import tempfile
from datetime import date
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from vericlaim import contract, llm_arbiter, loader, orchestrator, perturb
from vericlaim.models import Attachment, ClaimInput, Incident, Policy

WEB = Path(__file__).resolve().parent.parent / "web"
UPLOAD_LIMIT = 15 * 1024 * 1024
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")

app = FastAPI(title="VeriClaim", version="0.1.0")

_workdir = Path(tempfile.mkdtemp(prefix="vericlaim-"))
_cases: dict[str, perturb.Case] = {}


def _load_cases() -> None:
    _cases.clear()
    claim, policy = loader.load_sample_claim()
    _cases[claim.claim_id] = perturb.Case(claim.claim_id, "Demo claim (data/sample-claim)",
                                          claim, policy, "covered", "automatic", ["C-01", "C-05"], False, ["demo"])
    for case in perturb.dev_cases() + perturb.build(_workdir / "perturbations"):
        _cases[case.case_id] = case


_load_cases()


def _summary(case: perturb.Case) -> dict:
    c = case.claim
    return {
        "case_id": case.case_id,
        "description": case.description,
        "tags": case.tags,
        "expected": {"decision": case.expected_decision, "route": case.expected_route,
                     "citations": case.required_citations},
        "claim": c.model_dump(exclude={"base_dir"}),
        "policy": case.policy.model_dump(mode="json") if case.policy else None,
    }


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse((WEB / "index.html").read_text(encoding="utf-8"))


@app.get("/api/cases")
def list_cases() -> list[dict]:
    return [_summary(c) for c in _cases.values()]


@app.get("/api/policies")
def list_policies() -> list[dict]:
    return [p.model_dump(mode="json") for p in loader.load_policies().values()]


@app.get("/api/contract")
def get_contract() -> list[dict]:
    return [c.model_dump() for c in contract.load_index().clauses]


def _check_arbiter(arbiter: str) -> str:
    if arbiter not in ("rules", "llm"):
        raise HTTPException(400, "arbiter must be 'rules' or 'llm'")
    return arbiter


@app.get("/api/llm/status")
def llm_status() -> dict:
    return {"available": llm_arbiter.is_available(), "model": llm_arbiter.MODEL, "host": llm_arbiter.OLLAMA_HOST}


@app.post("/api/cases/{case_id}/run")
def run_case(case_id: str, arbiter: str = "rules") -> dict:
    case = _cases.get(case_id)
    if case is None:
        raise HTTPException(404, "Unknown case")
    result = orchestrator.run(case.claim, case.policy, arbiter_mode=_check_arbiter(arbiter))
    return {"case": _summary(case), "result": result.model_dump(mode="json")}


@app.get("/api/cases/{case_id}/files/{name}")
def get_file(case_id: str, name: str) -> FileResponse:
    case = _cases.get(case_id)
    if case is None:
        raise HTTPException(404, "Unknown case")
    for att in case.claim.attachments:
        if Path(att.path).name == name:
            path = case.claim.resolve(att)
            if path.is_file():
                media = "image/svg+xml" if path.suffix == ".svg" else None
                return FileResponse(path, media_type=media)
    raise HTTPException(404, "Attachment not found")


@app.post("/api/claims")
async def submit_claim(
    policy_id: str = Form(...),
    incident_date: str = Form(...),
    incident_type: str = Form(...),
    description: str = Form(""),
    estimated_amount_eur: float | None = Form(None),
    files: list[UploadFile] = File(default=[]),
    arbiter: str = Form("rules"),
) -> dict:
    """Upload a new synthetic claim (form + images + documents) and run it."""
    claim_id = f"CLM-UPL-{len([k for k in _cases if k.startswith('CLM-UPL')]) + 1:03d}"
    folder = _workdir / claim_id
    folder.mkdir(parents=True)
    attachments = []
    for f in files:
        if not f.filename:
            continue
        name = SAFE_NAME.sub("_", Path(f.filename).name)[:120] or "attachment"
        data = await f.read(UPLOAD_LIMIT + 1)
        if len(data) > UPLOAD_LIMIT:
            raise HTTPException(413, f"{name}: file too large")
        (folder / name).write_bytes(data)
        attachments.append(Attachment(path=name, type=loader.guess_type(name)))

    claim = ClaimInput(
        claim_id=claim_id,
        policy_id=policy_id,
        incident=Incident(date=incident_date, type=incident_type, description=description),
        estimated_amount_eur=estimated_amount_eur,
        attachments=attachments,
        declared_at=date.today().isoformat(),
        base_dir=str(folder),
    )
    policy: Policy | None = loader.load_policies().get(policy_id)
    case = perturb.Case(claim_id, "Claim submitted via the form", claim, policy,
                        "?", "?", [], False, ["upload"])
    _cases[claim_id] = case
    result = orchestrator.run(claim, policy, arbiter_mode=_check_arbiter(arbiter))
    return {"case": _summary(case), "result": result.model_dump(mode="json")}
