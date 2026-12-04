from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import insert

from studio import metrics, storage
from studio.domain import NewProject, project_document


@pytest.fixture
def db(tmp_path, monkeypatch):
    instance = storage.Store(tmp_path)
    monkeypatch.setattr(storage, "_instance", instance)
    yield instance
    instance.engine.dispose()


def project(db, fmt="ad"):
    runtime = {"ad": 30, "short": 60, "series": 600, "film": 2700}[fmt]
    doc = project_document(
        NewProject(title="Production test", format=fmt, duration=runtime)
    )
    doc.update(
        assets=[{"id": "take", "media_type": "image/png"}],
        shots=[
            {
                "id": "s",
                "title": "Opening",
                "duration": runtime,
                "approved": True,
                "asset_id": "take",
            }
        ],
    )
    with db.transaction() as c:
        return db.save(c, doc, "Fixture")


def entry(doc, **kwargs):
    return dict(
        version=doc["version"],
        request_id=uuid4(),
        evidence="Time sheet or review reference",
        recorder="Editor",
        **kwargs,
    )


def render(db, doc, mode):
    with db.transaction() as c:
        return db.add_record(
            c,
            doc["id"],
            "render",
            "completed",
            {
                "params": {"mode": mode, "language": "en", "aspect": "16:9"},
                "version": doc["version"],
                "outputs": {"video": {"sha256": "fixture"}},
            },
        )


def test_observed_costs_distinguish_usage_reservations_and_cut_duration(db):
    d = project(db)
    pid = d["id"]
    assert metrics.metrics(pid)["cost_per_accepted_shot_usd"] is None
    cost = metrics.Cost(**entry(d, category="editor", hours=2, amount_usd=100))
    metrics.record_cost(pid, cost)
    assert metrics.record_cost(pid, cost)["id"] == str(cost.request_id)
    with pytest.raises(storage.Conflict):
        metrics.record_cost(pid, cost.model_copy(update={"amount_usd": 99}))
    with db.transaction() as c:
        for state, amount in [
            ("reported", 4),
            ("estimated", 1),
            ("reserved", 3),
            ("unconfirmed", 5),
        ]:
            c.execute(
                insert(storage.spend).values(
                    id=str(uuid4()), project_id=pid, amount=amount, state=state
                )
            )
    render(db, d, "preview")
    result = metrics.metrics(pid)
    assert result["recorded_cost_usd"] == result["cost_per_accepted_shot_usd"] == 105
    assert result["editor_hours"] == 2 and result["hosted_usage_usd"]["reserved"] == 3
    assert result["cost_per_finished_minute_usd"] is None
    for _ in range(2):
        render(db, d, "master")
    assert metrics.metrics(pid)["cost_per_finished_minute_usd"] == 210


@pytest.mark.parametrize(
    "fmt,scope", [("short", "capacity"), ("series", "creative"), ("film", "buyer")]
)
def test_attributed_human_review_of_specific_render(db, fmt, scope):
    doc = project(db, fmt)
    pid = doc["id"]
    jid = render(db, doc, "preview" if scope == "capacity" else "master")
    body = metrics.Qualification(
        **entry(
            doc,
            scope=scope,
            decision="passed",
            render_id=jid,
            reviewer="Independent reviewer",
            affiliation="external",
        )
    )
    result = metrics.record_qualification(pid, body)
    assert result["format"] == fmt and result["reviewer"] == "Independent reviewer"
    records = metrics.metrics(pid)["qualifications"]
    assert [(r["scope"], r["current_cut"]) for r in records] == [(scope, True)]
    with db.transaction() as c:
        db.save(c, deepcopy(doc), "New cut", doc["version"])
    assert metrics.metrics(pid)["qualifications"][0]["current_cut"] is False
    assert metrics.metrics(pid)["cost_per_finished_minute_usd"] is None
    with pytest.raises(storage.Conflict):
        metrics.record_qualification(
            pid, body.model_copy(update={"request_id": uuid4()})
        )


def test_defect_tied_to_selected_take_and_evidence(db):
    doc = project(db)
    pid = doc["id"]
    body = metrics.Defect(
        **entry(doc, shot_id="s", description="Coat changes colour at the cut")
    )
    metrics.record_defect(pid, body)
    assert metrics.metrics(pid)["selected_defects"] == 1
    with pytest.raises(ValueError, match="selected media"):
        metrics.record_defect(
            pid, body.model_copy(update={"request_id": uuid4(), "shot_id": "missing"})
        )
    doc["shots"][0]["asset_id"] = None
    with db.transaction() as c:
        db.save(c, doc, "Replace take", doc["version"])
    result = metrics.metrics(pid)
    assert result["selected_defects"] == result["accepted_shots"] == 0
    assert result["defects"][0]["asset_id"] == "take"


def test_standalone_generated_retake_defects_bind_to_receipted_video(db):
    doc = project(db)
    parent = {"id": "parent", "media_type": "video/mp4", "sha256": "1" * 64}
    child = {
        "id": "child",
        "media_type": "video/mp4",
        "sha256": "2" * 64,
        "source": "local-generation",
        "provenance": {
            "shot": "s",
            "inputs": ["parent"],
            "generation": {"sha256": "2" * 64, "parent_sha256": "1" * 64},
        },
    }
    imported = dict(child, id="import", source="upload")
    wrong_output = dict(child, id="wrong_output", sha256="3" * 64)
    missing_parent = dict(
        child, id="wrong_parent", provenance=dict(child["provenance"], inputs=["take"])
    )
    still = dict(child, id="still", media_type="image/png")
    wrong_shot = dict(
        child, id="other_shot", provenance=dict(child["provenance"], shot="elsewhere")
    )
    doc["assets"].extend(
        [parent, child, imported, wrong_output, missing_parent, still, wrong_shot]
    )
    pid = doc["id"]
    with db.transaction() as c:
        doc = db.save(c, doc, "Library retakes", doc["version"])

    assert "child" in metrics.metrics(pid)["generated_retake_ids"]
    body = metrics.Defect(
        **entry(
            doc,
            shot_id="s",
            asset_id="child",
            description="The closed fist travels alongside the cup.",
        )
    )
    assert metrics.record_defect(pid, body) == metrics.record_defect(pid, body)
    summary = metrics.metrics(pid)
    assert summary["selected_defects"] == 0
    assert [(d["asset_id"], d["sha256"]) for d in summary["defects"]] == [
        ("child", "2" * 64)
    ]
    for asset in (imported, wrong_output, missing_parent, still, wrong_shot):
        with pytest.raises(ValueError, match="receipt|does not belong"):
            metrics.record_defect(
                pid,
                body.model_copy(
                    update={"request_id": uuid4(), "asset_id": asset["id"]}
                ),
            )
