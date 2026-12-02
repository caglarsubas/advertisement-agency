"""Brief-to-screenplay proposals and shot coverage, accepted atomically by the producer."""

import copy
import re
from typing import Literal

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import select, update

from .assistant import RequestProposal, budgeted_suggestion
from .domain import Model, apply_changes, identifier
from .series import project_context
from .storage import Conflict, records, store

router = APIRouter(prefix="/api/projects/{pid}/plans")
FORMAT = {
    "ad": "advertisement",
    "short": "vertical short episode",
    "series": "television episode",
    "film": "feature film",
}


class PlanRequest(Model):
    provider: str = "ollama"
    direction: str = Field(default="", max_length=1500)
    shot_id: str | None = None
    authorized_cost_usd: float | None = Field(default=None, ge=0)


class Beat(Model):
    title: str = Field(min_length=1, max_length=180)
    action: str = Field(min_length=1, max_length=2500)
    tr: str = Field(default="", max_length=1200)
    en: str = Field(default="", max_length=1200)


class CreativePlan(Model):
    concept: str = Field(min_length=1, max_length=4000)
    script: str = Field(min_length=1, max_length=20000)
    characters: list[str] = Field(default_factory=list, max_length=12)
    beats: list[Beat] = Field(min_length=2, max_length=10)


def plan_context(pid, body):
    doc = dict(store().project(pid), series_context=project_context(pid))
    if not doc["brief"].strip():
        raise ValueError("Write the brief before planning the production")
    shot = next((s for s in doc["shots"] if s["id"] == body.shot_id), None)
    if body.shot_id and shot is None:
        raise KeyError("Shot not found")
    if shot is None:
        doc["script"] = (
            ""  # A fresh concept follows the brief, independent of an earlier cut.
        )
    seconds = shot["duration"] if shot else doc["duration"]
    if seconds < 1:
        raise ValueError("This beat is too short to subdivide")
    subject = (
        f"Expand only this existing beat into camera coverage: {shot['title']} / {shot['description']}"
        if shot
        else "Create a complete first-draft story arc for the brief."
    )
    directive = (
        f"Write a production plan for a {seconds:g}-second {FORMAT[doc['format']]}. {subject}. "
        "Return one valid JSON object. Keys: concept (original logline), script (screenplay with action and dialogue), "
        "characters (list of short concrete character/product/location descriptions), beats (list of 3 or 4 objects, "
        "each with title, action, tr and en). tr and en are short Turkish and English spoken lines, or empty for silence. "
        "For episode or feature outlines use story sequences with dramatic progression. Do not fabricate measurable product claims. "
        "Use concise values. No surrounding markup. Director's request: "
        + body.direction
    )
    req = RequestProposal(
        target="/creative_plan",
        provider=body.provider,
        instruction=directive,
        authorized_cost_usd=body.authorized_cost_usd,
    )
    return doc, shot, seconds, req


@router.post("/estimate")
def estimate(pid: str, body: PlanRequest):
    from .providers import estimate_proposal

    doc, shot, seconds, req = plan_context(pid, body)
    return estimate_proposal(req.provider, req.target, "", req.instruction, doc)


@router.post("", status_code=201)
def draft(pid: str, body: PlanRequest):
    doc, shot, seconds, req = plan_context(pid, body)
    if req.provider == "offline":
        raise ValueError(
            "Select a local or hosted writing model for an original production plan"
        )
    result = budgeted_suggestion(pid, doc, req, "")
    raw = (
        result["after"]
        .strip()
        .removeprefix("```json")
        .removeprefix("```")
        .removesuffix("```")
        .strip()
    )
    try:
        plan = CreativePlan.model_validate_json(raw)
    except ValueError as exc:
        raise ValueError(
            "The model returned an incomplete production plan. The saved project is intact."
        ) from exc
    # Allocate on a common 24-frame-per-second planning grid and preserve the exact total.
    count = len(plan.beats)
    if seconds * 24 < count:
        raise ValueError("The selected beat has insufficient frames for this coverage")
    boundaries = [round(seconds * 24 * i / count) / 24 for i in range(count)] + [
        seconds
    ]
    shots = [
        dict(
            id=identifier(),
            title=b.title,
            description=b.action,
            duration=boundaries[i + 1] - boundaries[i],
            voiceover={k: getattr(b, k) for k in doc["languages"]},
            approved=False,
            entity_ids=shot.get("entity_ids", []) if shot else [],
        )
        for i, b in enumerate(plan.beats)
    ]
    source_text = doc["brief"] if not shot else shot["description"]
    notes = []
    for entity in doc["entities"]:
        name = entity["name"].strip()
        pattern = rf"(?<!\w){re.escape(name)}(?!\w)"
        if (
            name
            and re.search(pattern, source_text, re.IGNORECASE)
            and not re.search(pattern, plan.script, re.IGNORECASE)
        ):
            notes.append(
                f"The brief or beat names {name}; check its role in the proposed screenplay."
            )
    data = dict(
        continuity_notes=notes,
        provider=result["provider"],
        model=result["model"],
        usage=result["usage"],
        version=doc["version"],
        shot_id=body.shot_id,
        concept=plan.concept,
        script=plan.script,
        characters=plan.characters,
        shots=shots,
    )
    with store().transaction() as c:
        rid = store().add_record(c, pid, "plan", "pending", data)
    return dict(data, id=rid, status="pending")


@router.get("")
def plans(pid: str):
    with store().engine.connect() as c:
        store().project(pid, c)
        rows = c.execute(
            select(records)
            .where(records.c.project_id == pid, records.c.kind == "plan")
            .order_by(records.c.timestamp.desc())
        ).mappings()
        return [dict(r["data"], id=r["id"], status=r["state"]) for r in rows]


@router.post("/{rid}/{action}")
def decide(pid: str, rid: str, action: Literal["accept", "reject"]):
    with store().transaction() as c:
        doc = store().project(pid, c, lock=True)
        row = store().lookup(c, pid, rid, "plan", lock=True)
        data = row["data"]
        state = "accepted" if action == "accept" else "rejected"
        if row["state"] == state:
            return doc
        if row["state"] != "pending":
            raise Conflict("Production proposal already decided")
        if action == "accept":
            if doc["version"] != data["version"]:
                raise Conflict(
                    "This plan was based on a prior revision. Generate a fresh proposal."
                )
            if data["shot_id"]:
                changes = {"shots": [], "production": copy.deepcopy(doc["production"])}
                for s in doc["shots"]:
                    changes["shots"].extend(
                        data["shots"] if s["id"] == data["shot_id"] else [s]
                    )
                for unit in changes["production"]["units"]:
                    unit["shot_ids"] = [
                        child
                        for original in unit["shot_ids"]
                        for child in (
                            [s["id"] for s in data["shots"]]
                            if original == data["shot_id"]
                            else [original]
                        )
                    ]
            else:
                replacements = [
                    dict(
                        id=identifier(),
                        name=text.split(".", 1)[0][:120] or "Reference",
                        kind="reference",
                        description=text,
                    )
                    for text in data["characters"]
                    if text.strip()
                ]
                # Keep library references. The accepted full draft replaces the old shot list and its grouping.
                changes = {
                    "script": data["script"],
                    "shots": data["shots"],
                    "entities": doc["entities"] + replacements,
                    "production": dict(doc["production"], units=[]),
                    "timeline": {"tracks": []},
                }
            doc = store().save(
                c,
                apply_changes(doc, changes),
                "Accepted production plan",
                doc["version"],
            )
        c.execute(update(records).where(records.c.id == rid).values(state=state))
        return doc
