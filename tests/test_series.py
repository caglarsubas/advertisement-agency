from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from studio import series, storage
from studio.domain import (
    NewProject,
    apply_changes,
    ensure_locked_units,
    project_document,
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    instance = storage.Store(tmp_path)
    monkeypatch.setattr(storage, "_instance", instance)
    yield instance
    instance.engine.dispose()


def episode(db, name, format="series"):
    duration = {"series": 600, "short": 60, "film": 2700, "ad": 30}[format]
    project = project_document(NewProject(title=name, format=format, duration=duration))
    with db.transaction() as c:
        return db.save(c, project, "Created test production")


def update(db, current, **changes):
    with db.transaction() as c:
        return db.save(
            c,
            apply_changes(deepcopy(current), changes),
            "Test edit",
            current["version"],
        )


def test_episode_link_canon_history_and_continuity(db):
    first = episode(db, "The station")
    first = update(
        db,
        first,
        production={"series_bible": "Keep the line unbroken."},
        entities=[
            {
                "id": "night-shift",
                "name": "The guard",
                "kind": "character",
                "description": "Blue jacket.",
            }
        ],
    )
    second = episode(db, "The return", "short")
    sid = series.new_series(series.NewSeries(title="The line", project_id=first["id"]))[
        "id"
    ]
    placement = series.Placement(project_id=second["id"], episode=2)
    saved = series.link_episode(sid, placement)
    assert [e["title"] for e in saved["episodes"]] == ["The station", "The return"]
    assert saved["bible"] == "Keep the line unbroken."
    assert len(series.link_episode(sid, placement)["episodes"]) == 2
    with pytest.raises(storage.Conflict):
        series.link_episode(
            sid, series.Placement(project_id=episode(db, "Third")["id"])
        )
    with pytest.raises(storage.Conflict):
        series.new_series(series.NewSeries(title="Duplicate", project_id=second["id"]))
    assert len(series.collections()) == 1
    revised = series.Canon(
        version=1, bible="Carry the spare key.", entities=saved["entities"]
    )
    series.save_canon(sid, revised)
    with pytest.raises(storage.Conflict):
        series.save_canon(sid, revised)
    note = series.Continuity(
        project_id=second["id"],
        note="The guard has the spare key.",
        entity_ids=["night-shift"],
    )
    log = series.add_continuity(sid, note)["continuity"][0]
    assert log["episode_version"] == second["version"] and log["canon_version"] == 2
    assert (
        series.project_series(first["id"])["continuity"][0]["episode_title"]
        == "The return"
    )
    context = series.project_context(first["id"])
    assert (
        "S1 E2: The guard has the spare key." in context and "Blue jacket." in context
    )
    assert [r["version"] for r in series.canon_history(sid)] == [2, 1]
    series.unlink_episode(sid, second["id"])
    assert (
        series.project_series(second["id"]) is None
        and series.collection(sid)["continuity"][0] == log
    )


def test_series_routes_and_project_eligibility(db):
    app = FastAPI()
    app.include_router(series.router)
    client = TestClient(app)
    first = episode(db, "Warm clay", "short")
    r = client.post("/api/series", json={"title": "Pottery", "project_id": first["id"]})
    assert r.status_code == 201
    assert (
        client.get("/api/projects/" + first["id"] + "/series").json()["id"]
        == r.json()["id"]
    )
    with pytest.raises(ValueError, match="episode"):
        series.link_episode(
            r.json()["id"],
            series.Placement(project_id=episode(db, "Mug", "ad")["id"], episode=3),
        )


def test_immutable_cuts_and_reopen_as_new_revision(db):
    original = episode(db, "Clay", "film")
    pid = original["id"]
    original = update(db, original, script="Opening sequence")
    label = series.Cut(name="Producer cut", version=original["version"])
    cut = series.save_cut(pid, label)
    assert series.save_cut(pid, label)["id"] == cut["id"]
    revised = update(
        db,
        original,
        script="Revised opening",
        budget_usd=12,
        rights_notes="Current use approval",
    )
    with pytest.raises(storage.Conflict):
        series.save_cut(
            pid, series.Cut(name="PRODUCER CUT", version=revised["version"])
        )
    with pytest.raises(storage.Conflict):
        series.reopen(pid, cut["id"], series.Head(version=original["version"]))
    with db.engine.connect() as c:
        assert series.snapshot(c, pid, cut_id=cut["id"])["script"] == "Opening sequence"
        with pytest.raises(KeyError):
            series.snapshot(c, "another-project", cut_id=cut["id"])
        with pytest.raises(ValueError):
            series.snapshot(c, pid, version=1, cut_id=cut["id"])
    saved = series.reopen(pid, cut["id"], series.Head(version=revised["version"]))
    assert (
        saved["version"] == revised["version"] + 1
        and saved["script"] == original["script"]
    )
    assert saved["rights_notes"] == "Current use approval" and saved["budget_usd"] == 12
    assert (
        len(series.cuts(pid)) == 1 and series.cut_snapshot(pid, cut["id"]) == original
    )


def test_section_lock_guards_content_order_deletion_and_unlock(db):
    doc = episode(db, "Reel")
    doc = update(
        db, doc, shots=[{"id": i, "title": i, "duration": 200} for i in ("A", "B", "C")]
    )
    original = deepcopy(doc)
    unit = dict(
        id="act",
        kind="act",
        title="Act one",
        shot_ids=["A", "B"],
        assignee="Ayla",
        locked=True,
    )
    doc = update(db, doc, production={"units": [unit]})
    for field in ("title", "description", "asset_id"):
        changed = deepcopy(doc["shots"])
        changed[0][field] = "new"
        with pytest.raises(ValueError, match="Unlock"):
            update(db, doc, shots=changed)
    with pytest.raises(ValueError, match="Unlock"):
        update(db, doc, shots=[doc["shots"][1], doc["shots"][0], doc["shots"][2]])
    with pytest.raises(ValueError, match="Unlock"):
        update(db, doc, production={"units": []})
    with pytest.raises(ValueError, match="Unlock"):
        update(
            db,
            doc,
            production={
                "units": [{**unit, "locked": False, "notes": "changed while unlocking"}]
            },
        )
    with pytest.raises(ValueError, match="Unlock"):
        ensure_locked_units(doc, original)
    revised = deepcopy(doc["shots"])
    revised[2]["title"] = "New final beat"
    doc = update(db, doc, shots=revised)
    doc = update(db, doc, production={"units": [{**unit, "locked": False}]})
    revised[0]["title"] = "New opening"
    assert update(db, doc, shots=revised)["shots"][0]["title"] == "New opening"
