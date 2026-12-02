"""Series canon, cross-episode continuity and named references to immutable project edits."""

from typing import Literal

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import delete, select, update

from .domain import Document, Model, ensure_locked_units, identifier
from .storage import Conflict, projects, records, revisions, store

router = APIRouter(prefix="/api")
BASE = "/projects/{pid}"


class Placement(Model):
    project_id: str = Field(min_length=1, max_length=120)
    season: int = Field(default=1, ge=1, le=10000)
    episode: int = Field(default=1, ge=1, le=100000)


class NewSeries(Placement):
    title: str = Field(min_length=1, max_length=180, pattern=r"\S")


class SharedReference(Model):
    project_id: str = Field(min_length=1, max_length=120)
    asset_id: str = Field(min_length=1, max_length=120)


class SharedEntity(Model):
    id: str = Field(min_length=1, max_length=120)
    kind: Literal["character", "location"]
    name: str = Field(min_length=1, max_length=300, pattern=r"\S")
    description: str = Field(default="", max_length=16000)
    references: list[SharedReference] = Field(default_factory=list, max_length=100)


class Canon(Model):
    version: int = Field(ge=1)
    bible: str = Field(max_length=200000)
    entities: list[SharedEntity] = Field(max_length=500)


class Continuity(Model):
    project_id: str = Field(min_length=1, max_length=120)
    note: str = Field(min_length=1, max_length=12000, pattern=r"\S")
    entity_ids: list[str] = Field(default_factory=list, max_length=500)


class Cut(Model):
    name: str = Field(min_length=1, max_length=160, pattern=r"\S")
    version: int = Field(ge=1)


class Head(Model):
    version: int = Field(ge=1)


def snapshot(c, pid, version=None, cut_id=None):
    if version is not None and cut_id is not None:
        raise ValueError("Choose one project version or one named cut.")
    if cut_id is not None:
        version = store().lookup(c, pid, cut_id, "cut")["data"]["version"]
    if version is None:
        return store().project(pid, c)
    doc = c.execute(
        select(revisions.c.doc).where(
            revisions.c.project_id == pid, revisions.c.version == version
        )
    ).scalar_one_or_none()
    if doc is None:
        raise KeyError("Project revision not found")
    return doc


def _series(c, sid, lock=False):
    return store().lookup(c, sid, sid, "series", lock=lock)["data"]


def _events(c, sid, kind):
    rows = c.execute(
        select(records.c.id, records.c.timestamp, records.c.data)
        .where(records.c.project_id == sid, records.c.kind == kind)
        .order_by(records.c.timestamp.desc(), records.c.id)
    ).mappings()
    return [dict(row["data"], id=row["id"], timestamp=row["timestamp"]) for row in rows]


def _member(c, pid):
    return c.execute(
        select(records.c.data).where(
            records.c.id == "episode:" + pid, records.c.kind == "series_member"
        )
    ).scalar_one_or_none()


def project_context(pid: str) -> str:
    """Return bounded editorial context for this episode's assistant request."""
    with store().engine.connect() as c:
        member = _member(c, pid)
        if not member:
            return ""
        sid = member["series_id"]
        canon = _series(c, sid)
        context = [
            f"Series: {canon['title']}. Canon revision {canon['version']}.",
            canon["bible"][:1600],
        ]
        for entity in canon["entities"][:12]:
            context.append(
                f"{entity['kind']} {entity['name'][:80]}: {entity['description'][:180]}"
            )
        notes = c.execute(
            select(records.c.data)
            .where(records.c.project_id == sid, records.c.kind == "continuity")
            .order_by(records.c.timestamp.desc())
            .limit(5)
        ).scalars()
        for entry in notes:
            context.append(
                f"S{entry['season']} E{entry['episode']}: {entry['note'][:180]}"
            )
        return "\n".join(context)


def _view(c, doc):
    links = (
        c.execute(
            select(records.c.data).where(
                records.c.project_id == doc["id"], records.c.kind == "series_member"
            )
        )
        .scalars()
        .all()
    )
    names = {}
    if links:
        ids = [e["project_id"] for e in links]
        names = {
            p["id"]: p["title"]
            for p in c.execute(
                select(projects.c.doc).where(projects.c.id.in_(ids))
            ).scalars()
        }
    episodes = [dict(link, title=names[link["project_id"]]) for link in links]
    return dict(
        doc,
        episodes=sorted(episodes, key=lambda e: (e["season"], e["episode"])),
        continuity=_events(c, doc["id"], "continuity"),
    )


def _link(c, sid, spec, project):
    if project["format"] not in ("short", "series"):
        raise ValueError("Only short or long episode projects can belong to a series.")
    existing = _member(c, spec.project_id)
    if existing:
        if (existing["series_id"], existing["season"], existing["episode"]) == (
            sid,
            spec.season,
            spec.episode,
        ):
            return
        raise Conflict("This episode project already belongs to a series or slot.")
    for row in c.execute(
        select(records.c.data).where(
            records.c.project_id == sid, records.c.kind == "series_member"
        )
    ).scalars():
        if (row["season"], row["episode"]) == (spec.season, spec.episode):
            raise Conflict("This season and episode number are occupied.")
    store().add_record(
        c,
        sid,
        "series_member",
        "linked",
        dict(
            series_id=sid,
            project_id=project["id"],
            season=spec.season,
            episode=spec.episode,
        ),
        rid="episode:" + project["id"],
    )


@router.post("/series", status_code=201)
def new_series(body: NewSeries):
    with store().transaction() as c:
        project = store().project(body.project_id, c, lock=True)
        sid = identifier()
        shared = [
            SharedEntity.model_validate(
                {k: e[k] for k in ("id", "kind", "name", "description")}
            ).model_dump()
            for e in project["entities"]
            if e["kind"] in ("character", "location")
        ]
        original = {e["id"]: e for e in project["entities"]}
        for entity in shared:
            entity["references"] = [
                dict(project_id=project["id"], asset_id=aid)
                for aid in original[entity["id"]].get("asset_ids", [])
            ]
        doc = dict(
            id=sid,
            title=body.title,
            version=1,
            bible=project["production"]["series_bible"],
            entities=shared,
        )
        store().add_record(c, sid, "series", "active", doc, rid=sid)
        _link(c, sid, body, project)
        store().add_record(c, sid, "series_revision", "saved", doc)
        return _view(c, doc)


@router.get("/series")
def collections():
    with store().engine.connect() as c:
        docs = c.execute(
            select(records.c.data).where(records.c.kind == "series")
        ).scalars()
        return [{"id": d["id"], "title": d["title"]} for d in docs]


@router.get(BASE + "/series")
def project_series(pid: str):
    with store().engine.connect() as c:
        store().project(pid, c)
        member = _member(c, pid)
        return _view(c, _series(c, member["series_id"])) if member else None


@router.get("/series/{sid}")
def collection(sid: str):
    with store().engine.connect() as c:
        return _view(c, _series(c, sid))


@router.post("/series/{sid}/episodes")
def link_episode(sid: str, body: Placement):
    with store().transaction() as c:
        doc = _series(c, sid, lock=True)
        project = store().project(body.project_id, c, lock=True)
        _link(c, sid, body, project)
        return _view(c, doc)


@router.delete("/series/{sid}/episodes/{pid}")
def unlink_episode(sid: str, pid: str):
    with store().transaction() as c:
        doc = _series(c, sid, lock=True)
        store().project(pid, c, lock=True)
        store().lookup(c, sid, "episode:" + pid, "series_member")
        c.execute(delete(records).where(records.c.id == "episode:" + pid))
        return _view(c, doc)


@router.put("/series/{sid}/canon")
def save_canon(sid: str, body: Canon):
    if len(body.entities) != len({e.id for e in body.entities}):
        raise ValueError("Shared characters and locations must have unique IDs.")
    with store().transaction() as c:
        current = _series(c, sid, lock=True)
        if current["version"] != body.version:
            raise Conflict("Series canon changed. Reload before saving.")
        existing = {
            (r["project_id"], r["asset_id"])
            for e in current["entities"]
            for r in e.get("references", [])
        }
        lookups = {}
        for entity in body.entities:
            for ref in entity.references:
                if (ref.project_id, ref.asset_id) in existing:
                    continue
                if ref.project_id not in lookups:
                    store().lookup(c, sid, "episode:" + ref.project_id, "series_member")
                    lookups[ref.project_id] = {
                        a["id"] for a in store().project(ref.project_id, c)["assets"]
                    }
                if ref.asset_id not in lookups[ref.project_id]:
                    raise ValueError(
                        "Shared reference does not exist in its source episode."
                    )
        doc = dict(
            current,
            bible=body.bible,
            entities=[e.model_dump() for e in body.entities],
            version=body.version + 1,
        )
        c.execute(update(records).where(records.c.id == sid).values(data=doc))
        store().add_record(c, sid, "series_revision", "saved", doc)
        return _view(c, doc)


@router.get("/series/{sid}/canon/history")
def canon_history(sid: str):
    with store().engine.connect() as c:
        _series(c, sid)
        return _events(c, sid, "series_revision")


@router.post("/series/{sid}/continuity", status_code=201)
def add_continuity(sid: str, body: Continuity):
    with store().transaction() as c:
        doc = _series(c, sid, lock=True)
        link = store().lookup(c, sid, "episode:" + body.project_id, "series_member")[
            "data"
        ]
        project = store().project(body.project_id, c)
        if set(body.entity_ids) - {e["id"] for e in doc["entities"]}:
            raise ValueError(
                "Continuity refers to an unknown shared character or location."
            )
        store().add_record(
            c,
            sid,
            "continuity",
            "recorded",
            dict(
                **body.model_dump(),
                episode_title=project["title"],
                episode_version=project["version"],
                canon_version=doc["version"],
                season=link["season"],
                episode=link["episode"],
            ),
        )
        return _view(c, doc)


@router.post(BASE + "/cuts", status_code=201)
def save_cut(pid: str, body: Cut):
    with store().transaction() as c:
        store().project(pid, c, lock=True)
        snapshot(c, pid, version=body.version)
        name = body.name.strip()
        for row in _events(c, pid, "cut"):
            if row["name"].casefold() == name.casefold():
                if row["version"] == body.version:
                    return row
                raise Conflict("A different cut already uses this name.")
        member = _member(c, pid)
        data = dict(name=name, version=body.version)
        if member:
            canon = _series(c, member["series_id"])
            data.update(series_id=canon["id"], canon_version=canon["version"])
        rid = store().add_record(c, pid, "cut", "saved", data)
        row = store().lookup(c, pid, rid, "cut")
        return dict(data, id=rid, timestamp=row["timestamp"])


@router.get(BASE + "/cuts")
def cuts(pid: str):
    with store().engine.connect() as c:
        store().project(pid, c)
        return _events(c, pid, "cut")


@router.get(BASE + "/cuts/{cid}")
def cut_snapshot(pid: str, cid: str):
    with store().engine.connect() as c:
        return snapshot(c, pid, cut_id=cid)


@router.post(BASE + "/cuts/{cid}/reopen")
def reopen(pid: str, cid: str, body: Head):
    with store().transaction() as c:
        current = store().project(pid, c, lock=True)
        if body.version != current["version"]:
            raise Conflict("The current edit changed. Reload before reopening a cut.")
        previous = snapshot(c, pid, cut_id=cid)
        ensure_locked_units(current, previous)
        # Bring back editorial decisions while preserving current asset permissions and budget.
        previous.update(
            assets=current["assets"],
            budget_usd=current["budget_usd"],
            approvals=[],
            rights_notes=current["rights_notes"],
        )
        doc = Document.model_validate(previous).model_dump()
        return store().save(c, doc, f"Reopened named cut {cid}", current["version"])
