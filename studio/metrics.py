"""Production cost observations and revision-bound delivery qualification."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import func, select

from .domain import ASPECT, Model, picture_for
from .storage import Conflict, records, spend, store

router = APIRouter(prefix="/api/projects/{pid}/metrics", tags=["Production evidence"])


class Entry(Model):
    request_id: UUID
    version: int = Field(ge=1)
    evidence: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    recorder: str = Field(min_length=1, max_length=180, pattern=r"\S")


class Cost(Entry):
    category: Literal["editor", "gpu", "cpu", "other_invoice"]
    amount_usd: float = Field(ge=0, le=1e9)
    hours: float = Field(default=0, ge=0, le=1e6)


class Defect(Entry):
    asset_id: str | None = Field(default=None, min_length=1, max_length=160)
    aspect: ASPECT | None = None
    shot_id: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=4000, pattern=r"\S")


class Qualification(Entry):
    scope: Literal["capacity", "creative", "buyer"]
    decision: Literal["passed", "changes_requested"]
    render_id: str = Field(min_length=1, max_length=160)
    reviewer: str = Field(min_length=1, max_length=180, pattern=r"\S")
    affiliation: Literal["internal", "external"]


def _record(pid, kind, body, validate=None):
    db = store()
    data = body.model_dump(mode="json", exclude={"request_id"}, exclude_none=True)
    rid = str(body.request_id)
    with db.transaction() as c:
        doc = db.project(pid, c, lock=True)
        existing = (
            c.execute(select(records).where(records.c.id == rid)).mappings().first()
        )
        if existing:
            if (
                existing["project_id"] != pid
                or existing["kind"] != kind
                or existing["data"].get("input") != data
            ):
                raise Conflict("This entry ID already belongs to another observation")
            return {
                "id": rid,
                **existing["data"]["input"],
                **existing["data"]["context"],
            }
        if doc["version"] != body.version:
            raise Conflict(
                "The production changed. Reopen its current revision before recording evidence"
            )
        context = validate(c, doc) if validate else {}
        db.add_record(
            c, pid, kind, "recorded", {"input": data, "context": context}, rid=rid
        )
        return {"id": rid, **data, **context}


@router.post("/costs", status_code=201)
def record_cost(pid: str, body: Cost):
    if body.category == "editor" and body.hours <= 0:
        raise ValueError("Record the editor hours worked")
    return _record(pid, "cost_entry", body)


def _generated_retake_ids(assets):
    """Identify standalone retakes whose worker receipt binds the output and parent videos."""
    videos = {
        a["id"]: a
        for a in assets
        if a.get("media_type", "").startswith("video/") and a.get("sha256")
    }
    result = []
    for aid, asset in videos.items():
        provenance = asset.get("provenance") or {}
        if (
            asset.get("source") != "local-generation"
            or not provenance.get("shot")
            or provenance.get("job")
        ):
            continue
        generation = provenance.get("generation")
        inputs = provenance.get("inputs")
        if (
            not isinstance(generation, dict)
            or generation.get("sha256") != asset["sha256"]
            or not isinstance(inputs, list)
        ):
            continue
        parent_hash = generation.get("parent_sha256")
        if any(
            isinstance(source, str)
            and source != aid
            and source in videos
            and videos[source]["sha256"] == parent_hash
            for source in inputs
        ):
            result.append(aid)
    return result


@router.post("/defects", status_code=201)
def record_defect(pid: str, body: Defect):
    def check(c, doc):
        shot = next((shot for shot in doc["shots"] if shot["id"] == body.shot_id), None)
        asset_id = picture_for(shot, body.aspect) if shot else None
        target = body.asset_id or asset_id
        asset = next((a for a in doc["assets"] if a["id"] == target), None)
        if not shot or not asset:
            raise ValueError(
                "Choose selected media or a repair candidate for this shot"
            )
        if target != asset_id:
            provenance = asset.get("provenance") or {}
            if provenance.get("shot") != shot["id"]:
                raise ValueError("This candidate does not belong to the shot")
            if provenance.get("job"):
                run = store().lookup(c, pid, provenance["job"], "repair-loop")
                if (run["data"].get("result") or {}).get("asset_id") != target:
                    raise ValueError(
                        "This asset does not match the recorded repair output"
                    )
            elif target not in _generated_retake_ids(doc["assets"]):
                raise ValueError("This asset has no matching generated retake receipt")
        return {
            "shot_title": shot["title"],
            "asset_id": target,
            **({"sha256": asset["sha256"]} if asset.get("sha256") else {}),
        }

    return _record(pid, "continuity_defect", body, check)


@router.post("/qualifications", status_code=201)
def record_qualification(pid: str, body: Qualification):
    def check(c, doc):
        job = store().lookup(c, pid, body.render_id, "render")
        data = job["data"]
        if job["state"] != "completed" or "video" not in data.get("outputs", {}):
            raise ValueError("Select a completed render with a picture output")
        if body.scope == "buyer" and body.affiliation != "external":
            raise ValueError("A buyer decision needs an external reviewer")
        return {
            "render_version": data["version"],
            "mode": data["params"]["mode"],
            "language": data["params"]["language"],
            "aspect": data["params"]["aspect"],
            "format": doc["format"],
        }

    return _record(pid, "qualification", body, check)


@router.get("")
def metrics(pid: str):
    db = store()
    with db.engine.connect() as c:
        doc = db.project(pid, c)
        kinds = ("cost_entry", "continuity_defect", "qualification", "render")
        rows = (
            c.execute(
                select(records)
                .where(records.c.project_id == pid, records.c.kind.in_(kinds))
                .order_by(records.c.timestamp.desc())
            )
            .mappings()
            .all()
        )
        paid = dict(
            c.execute(
                select(spend.c.state, func.sum(spend.c.amount))
                .where(spend.c.project_id == pid)
                .group_by(spend.c.state)
            ).all()
        )
    entries = {kind: [] for kind in kinds[:-1]}
    masters, previews = [], []
    for row in rows:
        data = row["data"]
        if row["kind"] == "render":
            if row["state"] != "completed" or not data.get("outputs", {}).get("video"):
                continue
            (masters if data["params"]["mode"] == "master" else previews).append(
                {"id": row["id"], "version": data["version"], **data["params"]}
            )
        else:
            entries[row["kind"]].append(
                {
                    "id": row["id"],
                    "recorded_at": row["timestamp"],
                    **data["input"],
                    **data["context"],
                }
            )
    selected = {
        s["id"]: {frame: picture_for(s, frame) for frame in ("16:9", "9:16")}
        for s in doc["shots"]
    }
    accepted = sum(
        bool(s["approved"] and any(selected[s["id"]].values())) for s in doc["shots"]
    )
    for defect in entries["continuity_defect"]:
        pictures = selected.get(defect["shot_id"], {})
        defect["selected"] = (
            pictures.get(defect["aspect"]) == defect["asset_id"]
            if defect.get("aspect")
            else defect["asset_id"] in pictures.values()
        )
    for entry in entries["qualification"]:
        entry["current_cut"] = entry["render_version"] == doc["version"]
    costs = entries["cost_entry"]
    categories = {
        key: sum(c["amount_usd"] for c in costs if c["category"] == key)
        for key in ("editor", "gpu", "cpu", "other_invoice")
    }
    hours = sum(c["hours"] for c in costs if c["category"] == "editor")
    total = round(
        sum(categories.values()) + paid.get("reported", 0) + paid.get("estimated", 0), 8
    )
    has_cost = bool(costs or "reported" in paid or "estimated" in paid)
    current_master = any(m["version"] == doc["version"] for m in masters)
    minutes = doc["duration"] / 60 if current_master else 0
    return {
        "version": doc["version"],
        "generated_retake_ids": _generated_retake_ids(doc["assets"]),
        "accepted_shots": accepted,
        "total_shots": len(doc["shots"]),
        "finished_minutes": minutes,
        "editor_hours": hours,
        "cost_by_category_usd": categories,
        "hosted_usage_usd": paid,
        "recorded_cost_usd": total,
        "has_recorded_cost": has_cost,
        "cost_per_accepted_shot_usd": round(total / accepted, 6)
        if accepted and has_cost
        else None,
        "cost_per_finished_minute_usd": round(total / minutes, 6)
        if minutes and has_cost
        else None,
        "completed_previews": len(previews),
        "completed_masters": len(masters),
        "selected_defects": sum(d["selected"] for d in entries["continuity_defect"]),
        "costs": costs,
        "defects": entries["continuity_defect"],
        "qualifications": entries["qualification"],
    }
