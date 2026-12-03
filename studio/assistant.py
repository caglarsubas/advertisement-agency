import copy
import math
import re
from typing import Literal

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import func, insert, select, update

from .domain import Model, apply_changes, identifier
from .series import project_context
from .storage import Conflict, records, spend, store

router = APIRouter()
TARGET = re.compile(
    r"^/(?:brief|script|rights_notes|delivery_spec|production/(?:series_bible|continuity)|entities/\d+/(?:name|description)|shots/\d+/(?:title|description|voiceover/(?:en|tr)|overlay/(?:en|tr)|composition/(?:9:16|16:9)))$"
)


class RequestProposal(Model):
    provider: str = "offline"
    target: str = Field(max_length=200)
    instruction: str = Field(min_length=1, max_length=8000)
    authorized_cost_usd: float | None = Field(default=None, ge=0, le=10000)


def location(doc, target):
    if not TARGET.fullmatch(target):
        raise ValueError(
            "Choose an editable script, reference, shot or continuity field"
        )
    keys = target[1:].split("/")
    obj = doc
    identity = None
    try:
        for key in keys[:-1]:
            if isinstance(obj, list):
                obj = obj[int(key)]
                identity = obj.get("id")
            else:
                obj = obj[key]
        value = obj.get(keys[-1], "")
        if not isinstance(value, str):
            raise ValueError("Target must contain text")
        return obj, keys[-1], value, identity
    except (IndexError, KeyError) as exc:
        raise ValueError("Target is unavailable") from exc


@router.get("/api/providers")
def providers():
    from .providers import providers

    return providers()


@router.post("/api/providers/{provider}/test")
def test_connection(provider: str):
    from .providers import test_connection

    return test_connection(provider)


@router.post("/api/projects/{pid}/proposals/estimate")
def estimate(pid: str, body: RequestProposal):
    from .providers import estimate_proposal

    doc = dict(store().project(pid), series_context=project_context(pid))
    return estimate_proposal(
        body.provider, body.target, location(doc, body.target)[2], body.instruction, doc
    )


def budgeted_suggestion(pid, doc, body, before):
    from .providers import estimate_proposal, propose

    db = store()
    quote = estimate_proposal(body.provider, body.target, before, body.instruction, doc)
    reservation = None
    cap = quote["max_cost_usd"]
    if quote["paid"]:
        if body.authorized_cost_usd is None or body.authorized_cost_usd < cap:
            raise ValueError(
                "Review and authorize the quoted maximum before a hosted request"
            )
        with db.transaction() as c:
            current = db.project(pid, c, lock=True)
            if current["version"] != doc["version"]:
                raise Conflict("Project changed before paid request")
            total = c.execute(
                select(func.coalesce(func.sum(spend.c.amount), 0)).where(
                    spend.c.project_id == pid
                )
            ).scalar_one()
            if total + cap > current["budget_usd"] + 1e-9:
                raise ValueError("Project budget would be exceeded")
            reservation = identifier()
            c.execute(
                insert(spend).values(
                    id=reservation, project_id=pid, amount=cap, state="reserved"
                )
            )
    try:
        suggestion = propose(
            body.provider,
            body.target,
            before,
            body.instruction,
            doc,
            authorized_cost_usd=cap if reservation else None,
        )
        if not isinstance(suggestion.get("after"), str):
            raise ValueError("Provider returned an invalid proposal")
    except Exception:
        if reservation:
            with db.transaction() as c:
                c.execute(
                    update(spend)
                    .where(spend.c.id == reservation)
                    .values(state="unconfirmed")
                )
        raise
    with db.transaction() as c:
        if reservation:
            usage = suggestion.get("usage") or {}
            cost = usage.get("estimated_cost_usd") if usage.get("reported") else cap
            amount = (
                cost
                if isinstance(cost, (int, float)) and math.isfinite(cost) and cost >= 0
                else cap
            )
            c.execute(
                update(spend)
                .where(spend.c.id == reservation)
                .values(
                    amount=amount,
                    state="reported" if usage.get("reported") else "estimated",
                )
            )
    return suggestion


@router.post("/api/projects/{pid}/proposals", status_code=201)
def proposal(pid: str, body: RequestProposal):
    db = store()
    doc = dict(db.project(pid), series_context=project_context(pid))
    _, _, before, identity = location(doc, body.target)
    suggestion = budgeted_suggestion(pid, doc, body, before)
    with db.transaction() as c:
        data = dict(
            suggestion,
            target=body.target,
            before=before,
            base_version=doc["version"],
            target_id=identity,
        )
        rid = db.add_record(c, pid, "proposal", "pending", data)
    return dict(data, id=rid, status="pending")


@router.get("/api/projects/{pid}/spend")
def project_spend(pid: str):
    with store().engine.connect() as c:
        doc = store().project(pid, c)
        amounts = c.execute(
            select(spend.c.state, func.sum(spend.c.amount))
            .where(spend.c.project_id == pid)
            .group_by(spend.c.state)
        ).all()
        return {
            "budget_usd": doc["budget_usd"],
            "used_or_reserved_usd": sum(row[1] for row in amounts),
            "by_state": dict(amounts),
        }


@router.get("/api/projects/{pid}/proposals")
def proposals(pid: str):
    with store().engine.connect() as c:
        store().project(pid, c)
        rows = c.execute(
            select(records)
            .where(records.c.project_id == pid, records.c.kind == "proposal")
            .order_by(records.c.timestamp.desc())
        ).mappings()
        return [dict(row["data"], id=row["id"], status=row["state"]) for row in rows]


@router.post("/api/projects/{pid}/proposals/{rid}/{action}")
def decide(pid: str, rid: str, action: Literal["accept", "reject"]):
    with store().transaction() as c:
        doc = store().project(pid, c, lock=True)
        row = store().lookup(c, pid, rid, "proposal", lock=True)
        state = "accepted" if action == "accept" else "rejected"
        if row["state"] == state:
            return doc
        if row["state"] != "pending":
            raise Conflict("This proposal has already been decided")
        data = row["data"]
        if action == "accept":
            draft = copy.deepcopy(doc)
            parent, key, before, identity = location(draft, data["target"])
            if data["before"] != before or data["target_id"] != identity:
                raise Conflict("The proposal target changed. Request a new proposal.")
            parent[key] = data["after"]
            top = data["target"].split("/")[1]
            doc = store().save(
                c,
                apply_changes(doc, {top: draft[top]}),
                "Accepted proposal for " + data["target"],
                doc["version"],
            )
        c.execute(update(records).where(records.c.id == rid).values(state=state))
        return doc
