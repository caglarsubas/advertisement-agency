import copy
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from studio import storage
from studio.api import app
from studio.domain import (
    Document,
    NewProject,
    apply_changes,
    asset_refs,
    cleared_snapshot,
    picture_for,
    project_document,
)
from studio.ingredients import generation_inputs


def source(aid, media="image/png", **props):
    return {
        "id": aid,
        "name": aid,
        "media_type": media,
        "kind": media.split("/")[0],
        "rights": "Original studio art",
        **props,
    }


def production():
    doc = project_document(NewProject(title="Framing check", template="product"))
    doc["shots"] = doc["shots"][:1]
    shot = doc["shots"][0]
    shot.update(
        duration=doc["duration"],
        voiceover={},
        asset_id="wide",
        aspect_assets={"9:16": "tall"},
        approved=True,
    )
    doc["assets"] = [
        source("wide"),
        source("tall", provenance={"inputs": ["art"]}),
        source("art"),
    ]
    doc.update(
        rights_notes="Original plates, approved by producer.",
        approvals=[{"stage": "script"}, {"stage": "boards"}],
    )
    return doc


def test_selection_and_legacy_edits():
    doc = production()
    shot = doc["shots"][0]
    assert picture_for(shot, "9:16") == "tall"
    assert picture_for(shot, "16:9") == "wide"
    assert asset_refs(doc, "9:16") == {"tall", "art"}
    assert asset_refs(doc, "16:9") == {"wide"}
    assert asset_refs(doc) == {"tall", "art", "wide"}
    shot["keyframe_id"] = "art"
    for frame, expected in (("9:16", "tall"), ("16:9", "art")):
        assert generation_inputs(doc, shot, "video", "en", frame)["references"] == [
            expected
        ]
    assert generation_inputs(doc, shot, "video", "en", "9:16", reference="wide")[
        "references"
    ] == ["wide"]

    legacy = copy.deepcopy(shot)
    del legacy["aspect_assets"]
    saved = apply_changes(copy.deepcopy(doc), {"shots": [legacy]})
    assert saved["shots"][0]["aspect_assets"] == {"9:16": "tall"}
    assert saved["shots"][0]["approved"]
    saved = apply_changes(saved, {"shots": [dict(legacy, aspect_assets={})]})
    assert picture_for(saved["shots"][0], "9:16") == "wide"
    assert not saved["shots"][0]["approved"]

    changed = copy.deepcopy(doc)
    changed["assets"][1]["rights"] = "Revoked"
    cleared_snapshot(doc, changed, "16:9")
    with pytest.raises(ValueError, match="Rights changed"):
        cleared_snapshot(doc, changed, "9:16")


def test_reference_validation_and_mixed_media_trims():
    doc = production()
    shot = doc["shots"][0]
    doc["assets"].append(source("sound", "audio/wav"))
    for override in ({"9:16": "missing"}, {"3:2": "tall"}, {"9:16": "sound"}):
        shot["aspect_assets"] = override
        with pytest.raises(ValueError):
            Document.model_validate(doc)
    doc["assets"][0].update(media_type="video/mp4", duration_seconds=6)
    shot.update(source_start=2, aspect_assets={"9:16": "tall"})
    Document.model_validate(doc)
    doc["assets"][1].update(media_type="video/mp4", duration_seconds=1)
    with pytest.raises(ValueError, match="inside each selected video"):
        Document.model_validate(doc)


def test_frame_clearance_master_admission_and_observations(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STUDIO_WORKER", "manual")
    monkeypatch.delenv("STUDIO_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(storage, "_instance", None)
    with TestClient(app) as client:
        doc = production()
        db = storage.store()
        with db.transaction() as c:
            db.save(c, doc, "Test production")
        path = "/api/projects/" + doc["id"]

        def approve(frame=None):
            body = {"stage": "final", "reviewer": "Producer"}
            if frame:
                body["aspect"] = frame
            return client.post(path + "/approvals", json=body)

        def master(frame):
            return client.post(
                path + "/renders",
                json={"mode": "master", "language": "en", "aspect": frame},
            )

        def qc(frame):
            return client.get(
                path + "/qc", params={"language": "en", "aspect": frame}
            ).json()

        assert approve("16:9").status_code == 200
        assert qc("16:9")["ready"] and not qc("9:16")["ready"]
        assert master("16:9").status_code == 202
        assert master("9:16").status_code == 422
        assert approve().status_code == 200
        assert master("9:16").status_code == 202
        version = client.get(path).json()["version"]
        assert (
            client.post(
                path + "/metrics/defects",
                json=dict(
                    request_id=str(uuid4()),
                    version=version,
                    recorder="Editor",
                    evidence="frame 1",
                    description="check carton",
                    shot_id=doc["shots"][0]["id"],
                    aspect="9:16",
                ),
            ).json()["asset_id"]
            == "tall"
        )
        assert client.get(path + "/metrics").json()["selected_defects"] == 1
        update = client.patch(
            path + "/assets/art/rights",
            json={"expected_rights_version": 1, "rights": "Revoked"},
        )
        assert update.status_code == 200, update.text
        assert qc("16:9")["ready"] and master("16:9").status_code == 202
        assert not qc("9:16")["ready"] and master("9:16").status_code == 422
        assert approve("9:16").status_code == 422
        finals = [
            r for r in client.get(path).json()["approvals"] if r["stage"] == "final"
        ]
        assert [r["aspect"] for r in finals] == ["16:9"]
        with db.transaction() as c:
            latest = db.project(doc["id"], c)
            latest["assets"][2].update(
                rights="Approved",
                source="local-generation",
                provenance={
                    "generation": {"model": "image", "revision": "unknown-model-build"}
                },
            )
            db.save(c, latest, "Update provenance", latest["version"])
        for frame, ok in [("16:9", True), ("9:16", False)]:
            assert (
                next(c["ok"] for c in qc(frame)["checks"] if c["id"] == "model_rights")
                is ok
            )
    db.engine.dispose()


def test_editorial_import_verifies_selected_frame_and_preserves_video_inpoint():
    import opentimelineio as otio

    from studio.conform import conform_picture

    doc = production()
    doc["shots"][0]["source_start"] = 2
    doc["assets"][0].update(name="wide.mp4", media_type="video/mp4", duration_seconds=4)
    doc["assets"][1]["name"] = "tall.png"
    frame = otio.opentime.RationalTime
    timeline = otio.schema.Timeline(metadata={"studio": {"aspect": "9:16"}})
    picture = otio.schema.Track(name="Picture", kind=otio.schema.TrackKind.Video)
    timeline.tracks.append(picture)
    item = otio.schema.Clip(
        name=doc["shots"][0]["title"],
        source_range=otio.opentime.TimeRange(
            frame(0, 24), frame(doc["duration"] * 24, 24)
        ),
        media_reference=otio.schema.ExternalReference(target_url="assets/00002.png"),
        metadata={"studio": {"shot_id": doc["shots"][0]["id"]}},
    )
    picture.append(item)
    restored = conform_picture(copy.deepcopy(doc), timeline)["shots"][0]
    assert restored["aspect_assets"] == {"9:16": "tall"}
    assert restored["source_start"] == 2
    timeline.metadata["studio"]["aspect"] = "16:9"
    with pytest.raises(ValueError, match="External media"):
        conform_picture(copy.deepcopy(doc), timeline)
    del timeline.metadata["studio"]["aspect"]
    item.media_reference.target_url = "assets/00001.mp4"
    assert (
        conform_picture(copy.deepcopy(doc), timeline)["shots"][0]["asset_id"] == "wide"
    )
