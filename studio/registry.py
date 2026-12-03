"""Commercial-use decisions for exact locally generated model revisions."""

from datetime import date
from typing import Literal

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import select

from .domain import Model, asset_refs
from .storage import records, store

router = APIRouter(prefix="/api/model-rights")


class Decision(Model):
    model: str = Field(min_length=1, max_length=200)
    revision: str = Field(min_length=1, max_length=240)
    revision_kind: Literal["immutable", "hosted_route"] = "immutable"
    decision: Literal["approved", "restricted", "withdrawn"]
    license: str = Field(min_length=1, max_length=300)
    source: str = Field(min_length=1, max_length=1600)
    permitted_use: str = Field(min_length=1, max_length=3200)
    territories: list[str] = Field(min_length=1, max_length=64)
    reviewer: str = Field(min_length=1, max_length=180)
    expiry: date | None = None


@router.get("")
def decisions():
    with store().engine.connect() as c:
        return [
            dict(r["data"], recorded_at=r["timestamp"])
            for r in c.execute(
                select(records)
                .where(records.c.kind == "model-rights")
                .order_by(records.c.timestamp.desc())
            ).mappings()
        ]


@router.post("", status_code=201)
def record(body: Decision):
    if body.revision.lower() in {"main", "latest", "operator-provisioned", "unknown"}:
        raise ValueError("Record an immutable revision or checksum")
    with store().transaction() as c:
        # Each decision is append-only so withdrawal and renewal retain their audit trail.
        rid = store().add_record(
            c, "studio", "model-rights", body.decision, body.model_dump(mode="json")
        )
        return {"id": rid, **body.model_dump(mode="json")}


def generation_checks(doc, c, territory="TR", aspect=None):
    generated = {}
    used = asset_refs(doc, aspect)
    for a in doc["assets"]:
        if a["id"] not in used or a.get("source") not in {
            "local-generation",
            "hosted-generation",
        }:
            continue
        provenance = a.get("provenance") or {}
        for info in [
            provenance.get("generation", {}),
            *provenance.get("generation_chain", []),
        ]:
            generated[
                (
                    info.get("model", ""),
                    info.get("revision", ""),
                    "hosted_route"
                    if info.get("immutable_revision") is False
                    else "immutable",
                )
            ] = a["name"]
    if not generated:
        return []
    rows = c.execute(
        select(records.c.data)
        .where(records.c.kind == "model-rights")
        .order_by(records.c.timestamp.desc())
    ).scalars()
    latest = {}
    for d in rows:
        latest.setdefault(
            (d["model"], d["revision"], d.get("revision_kind", "immutable")), d
        )
    issues = []
    for pair, name in generated.items():
        d = latest.get(pair) or {}
        areas = {t.upper() for t in d.get("territories", [])}
        if (
            d.get("decision") != "approved"
            or (d.get("expiry") and d["expiry"] < date.today().isoformat())
            or not areas & {territory.upper(), "WORLDWIDE", "*"}
        ):
            issues.append(f"{name} requires model clearance for {pair[0]} at {pair[1]}")
    return issues
