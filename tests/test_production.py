import copy
import io
from concurrent.futures import ThreadPoolExecutor
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from studio import storage
from studio.api import app


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STUDIO_WORKER", "manual")
    monkeypatch.delenv("STUDIO_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(storage, "_instance", None)
    with TestClient(app) as client:
        yield client
    storage.store().engine.dispose()


def pilot(client):
    return client.post(
        "/api/projects", json={"title": "Forma", "template": "product", "duration": 20}
    ).json()


@pytest.mark.parametrize(
    ("duration", "languages"), [(10, ["en"]), (31, ["tr"]), (60, ["tr", "en"])]
)
def test_cafe_template_is_an_editable_timed_plan(studio, duration, languages):
    response = studio.post(
        "/api/projects",
        json={
            "title": "First Cup",
            "template": "cafe",
            "duration": duration,
            "languages": languages,
        },
    )
    assert response.status_code == 201, response.text
    doc = response.json()
    shots = doc["shots"]
    assert [s["id"] for s in shots] == [
        "arrival",
        "counter",
        "extraction",
        "service",
        "sip",
    ]
    assert sum(s["duration"] for s in shots) == pytest.approx(duration)
    assert all(s["duration"] > 0 for s in shots)
    assert ("ISTANBUL SIDE STREET" in doc["script"]) == ("en" in languages)
    assert ("BİR ARA SOKAK" in doc["script"]) == ("tr" in languages)
    ingredients = {e["id"]: e for e in doc["entities"]}
    assert {e["kind"] for e in ingredients.values()} == {
        "character",
        "location",
        "prop",
        "sound",
    }
    assert all(ingredients[i]["description"] for s in shots for i in s["entity_ids"])
    assert all(
        "ambience" in s["entity_ids"] and set(s["composition"]) == {"16:9", "9:16"}
        for s in shots
    )
    assert doc["production"]["continuity"]
    assert not any(
        s["approved"]
        or s["asset_id"]
        or s["aspect_assets"]
        or s["keyframe_id"]
        or s["voiceover"]
        or s["voice_asset_id"]
        for s in shots
    )
    assert not any(e["asset_ids"] for e in ingredients.values())
    assert not doc["assets"] and not doc["approvals"] and not doc["timeline"]["tracks"]
    path = "/api/projects/" + doc["id"]
    assert studio.get(path).json()["template"] == "cafe"
    shots[0]["description"] = "Follow the customer through the door."
    edited = studio.patch(
        path, json={"version": doc["version"], "changes": {"shots": shots}}
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["shots"][0]["description"] == shots[0]["description"]


@pytest.mark.parametrize(
    ("kind", "duration"), [("short", 60), ("series", 600), ("film", 2700)]
)
def test_cafe_template_only_applies_to_advertisements(studio, kind, duration):
    request = {"title": "Production", "format": kind, "duration": duration}
    assert (
        studio.post("/api/projects", json={**request, "template": "cafe"}).status_code
        == 422
    )
    for payload in [request, {**request, "template": "blank"}]:
        response = studio.post("/api/projects", json=payload)
        assert response.status_code == 201, response.text
        assert response.json()["shots"] == []


def test_audio_excerpt_preserves_original_and_links_sample_accurate_wav(
    studio, tmp_path
):
    import hashlib
    import json
    import struct
    import subprocess
    import wave

    from studio.domain import asset_refs
    from studio.media import render_project

    d = pilot(studio)
    project = "/api/projects/" + d["id"]
    original = io.BytesIO()
    with wave.open(original, "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(
            struct.pack("<h", 9000) * 12000 + struct.pack("<h", -9000) * 12000
        )
    data = original.getvalue()
    source = studio.post(
        project + "/assets",
        files={"file": ("actor.wav", data, "audio/wav")},
        data={"kind": "voice", "rights": "Licensed source"},
    ).json()
    endpoint = source["url"] + "/excerpt"
    for invalid in [{"start": 0.6, "end": 0.4}, {"start": 0, "end": 2}]:
        assert studio.post(endpoint, json=invalid).status_code == 422
    res = studio.post(endpoint, json={"start": 0.4, "end": 0.6})
    assert res.status_code == 201, res.text
    take = res.json()
    assert take["duration_seconds"] == 0.2 and take["rights"] == "Unreviewed"
    assert take["id"] != source["id"] and take["kind"] == "voice"
    assert take["provenance"]["inputs"] == [source["id"]]
    assert take["provenance"]["source_sha256"] == hashlib.sha256(data).hexdigest()
    assert take["provenance"]["fade_seconds"] == 0.01
    raw = studio.get(take["url"]).content
    assert hashlib.sha256(raw).hexdigest() == take["sha256"]
    pcm = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "pipe:1"],
        input=raw,
        capture_output=True,
        check=True,
    ).stdout
    samples = struct.unpack("<4800h", pcm)
    assert samples[0] == samples[-1] == 0
    assert 4000 < samples[120] < 5000 and -5000 < samples[-121] < -4000
    assert samples[1200] == 9000 and samples[3600] == -9000
    doc = studio.get(project).json()
    assert doc["assets"][0] == source and studio.get(source["url"]).content == data
    doc["shots"][0]["voice_asset_id"] = {"en": take["id"]}
    assert {source["id"], take["id"]} <= asset_refs(doc)
    doc["shots"] = [dict(doc["shots"][0], duration=0.2)]
    paths = {a["id"]: storage.store().resolve(a["sha256"]) for a in doc["assets"]}
    result = render_project(doc, paths, tmp_path / "cut", "en", "16:9", "preview")
    evidence = json.loads((tmp_path / "cut" / result["manifest"]).read_text())[
        "source_assets"
    ]
    assert {a["id"]: a["used_directly"] for a in evidence} == {
        source["id"]: False,
        take["id"]: True,
    }


def test_formats_and_saved_edits(studio):
    for kind, low, high in [
        ("ad", 10, 60),
        ("short", 60, 300),
        ("series", 600, 2700),
        ("film", 2700, 7200),
    ]:
        for runtime in [low, high]:
            assert (
                studio.post(
                    "/api/projects",
                    json={"format": kind, "duration": runtime, "title": "Title"},
                ).status_code
                == 201
            )
        assert (
            studio.post(
                "/api/projects",
                json={"format": kind, "duration": high + 1, "title": "Title"},
            ).status_code
            == 422
        )
    d = pilot(studio)
    path = "/api/projects/" + d["id"]
    req = {"version": 1, "changes": {"brief": "A new brief"}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(
            pool.map(lambda _: studio.patch(path, json=req).status_code, range(2))
        )
    assert sorted(statuses) == [200, 409]
    assert (
        studio.post(path + "/revisions/1/restore", json={"version": 2}).json()["brief"]
        == d["brief"]
    )


def test_approval_and_review(studio):
    d = pilot(studio)
    p = "/api/projects/" + d["id"]
    assert studio.post(p + "/renders", json={"mode": "master"}).status_code == 422
    assert (
        studio.post(
            p + "/approvals", json={"stage": "script", "reviewer": "editor"}
        ).status_code
        == 200
    )
    invite = studio.post(p + "/reviews", json={"label": "Brand"}).json()
    assert studio.get(invite["url"]).status_code == 200
    assert (
        studio.post(
            invite["url"],
            data={
                "decision": "changes",
                "reviewer": "Brand",
                "notes": "Try a longer pack shot",
            },
        ).status_code
        == 200
    )
    assert studio.get(p + "/reviews").json()[0]["notes"].startswith("Try")
    assert studio.delete(p + "/reviews/" + invite["id"]).status_code == 200
    assert studio.get(invite["url"]).status_code == 404


def test_stale_suggestion_and_isolated_target(studio):
    d = pilot(studio)
    p = "/api/projects/" + d["id"]
    req = {
        "target": "/shots/0/description",
        "instruction": "Shorten the text",
        "provider": "offline",
    }
    proposal = studio.post(p + "/proposals", json=req)
    assert proposal.status_code == 201, proposal.text
    rid = proposal.json()["id"]
    changed = copy.deepcopy(d["shots"])
    changed.reverse()
    assert (
        studio.patch(p, json={"version": 1, "changes": {"shots": changed}}).status_code
        == 200
    )
    assert studio.post(p + "/proposals/" + rid + "/accept").status_code == 409
    assert studio.post(p + "/proposals/" + rid + "/reject").status_code == 200
    assert studio.get(p + "/proposals").json()[0]["status"] == "rejected"


def test_archive_and_inputs(studio):
    d = pilot(studio)
    p = "/api/projects/" + d["id"]
    image = io.BytesIO()
    Image.new("RGB", (24, 24), "green").save(image, "PNG")
    a = studio.post(
        p + "/assets",
        files={"file": ("test.png", image.getvalue(), "image/png")},
        data={"rights": "Studio original"},
    ).json()
    assert (
        a["media_type"] == "image/png"
        and studio.get(a["url"]).content == image.getvalue()
    )
    assert (
        studio.post(
            p + "/assets", files={"file": ("bad.png", b"<html>", "image/png")}
        ).status_code
        == 422
    )
    assert (
        studio.post(
            p + "/assets",
            files={"file": ("brief.fountain", b"INT. DEMO - DAY", "text/plain")},
        ).status_code
        == 201
    )
    d = studio.get(p).json()
    text = studio.post(p + "/assets/" + d["assets"][-1]["id"] + "/inspect", json={})
    assert text.json()["text"] == "INT. DEMO - DAY"
    d["shots"][0]["asset_id"] = a["id"]
    assert (
        studio.patch(
            p, json={"version": d["version"], "changes": {"shots": d["shots"]}}
        ).status_code
        == 200
    )
    archive = studio.get(p + "/bundle")
    assert archive.status_code == 200, archive.text[:100]
    restored = studio.post(
        "/api/archives/restore",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert restored.status_code == 201, restored.text
    assert (
        restored.json()["id"] != d["id"]
        and restored.json()["assets"][0]["sha256"] == a["sha256"]
    )
    assert studio.get(restored.json()["assets"][0]["url"]).content == image.getvalue()
    corrupt = io.BytesIO()
    with ZipFile(io.BytesIO(archive.content)) as actual, ZipFile(corrupt, "w") as bad:
        for name in actual.namelist():
            bad.writestr(
                name, b"tampered" if name == "project.json" else actual.read(name)
            )
    assert (
        studio.post(
            "/api/archives/restore", files={"file": ("bad.zip", corrupt.getvalue())}
        ).status_code
        == 422
    )


def test_real_render_frozen_snapshot(studio):
    from studio.jobs import run_one

    d = pilot(studio)
    p = "/api/projects/" + d["id"]
    j = studio.post(
        p + "/renders", json={"language": "tr", "aspect": "9:16", "mode": "preview"}
    ).json()
    assert j["status"] == "queued"
    studio.patch(
        p, json={"version": 1, "changes": {"title": "Later title"}}
    ).raise_for_status()
    run_one(d["id"], j["id"])
    result = studio.get(p + "/jobs/" + j["id"]).json()
    assert result["status"] == "completed", result
    assert result["version"] == 1
    assert studio.get(result["files"]["video"]).headers["content-type"] == "video/mp4"
    assert "Forma" in studio.get(result["files"]["caption"]).text
    assert studio.get(result["files"]["manifest"]).json()
    invite = studio.post(
        p + "/reviews", json={"label": "Final review", "job_id": j["id"]}
    ).json()
    assert studio.get(invite["url"] + "/video").status_code == 200


def test_budget_and_ambiguous_failures(studio, monkeypatch):
    from studio import providers

    d = pilot(studio)
    p = "/api/projects/" + d["id"]
    req = {
        "target": "/brief",
        "instruction": "Try another",
        "provider": "openai",
        "authorized_cost_usd": 0.8,
    }
    monkeypatch.setattr(
        providers, "estimate_proposal", lambda *a: {"max_cost_usd": 0.8, "paid": True}
    )

    def fail(*a, **kw):
        raise ValueError("Unconfirmed provider request")

    monkeypatch.setattr(providers, "propose", fail)
    assert "budget" in studio.post(p + "/proposals", json=req).text
    studio.patch(
        p, json={"version": 1, "changes": {"budget_usd": 1}}
    ).raise_for_status()
    assert "Unconfirmed" in studio.post(p + "/proposals", json=req).text
    assert studio.get(p + "/spend").json()["by_state"] == {"unconfirmed": 0.8}
    assert "budget" in studio.post(p + "/proposals", json=req).text


def test_producer_auth_and_reviewer_scope(studio, monkeypatch):
    d = pilot(studio)
    url = studio.post(
        "/api/projects/" + d["id"] + "/reviews", json={"label": "Guest"}
    ).json()["url"]
    monkeypatch.setenv("STUDIO_ACCESS_TOKEN", "local-test-only")
    assert studio.get("/api/projects").status_code == 401
    assert studio.get(url).status_code == 200
    assert (
        studio.get(
            "/api/projects", headers={"authorization": "Bearer local-test-only"}
        ).status_code
        == 200
    )
    assert (
        studio.post(
            "/login",
            data={"token": "local-test-only"},
            headers={"origin": "https://elsewhere.invalid"},
        ).status_code
        == 403
    )


def test_stale_rights_and_revoked_voice(studio, monkeypatch):
    import wave

    from studio.jobs import run_one
    from studio.workers import inference

    d = pilot(studio)
    p = "/api/projects/" + d["id"]
    wav = io.BytesIO()
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(bytes(16000))
    a = studio.post(
        p + "/assets",
        files={"file": ("voice.wav", wav.getvalue(), "audio/wav")},
        data={"rights": "Studio use", "consent": "Signed by voice owner"},
    ).json()
    monkeypatch.setattr(
        inference, "local_capabilities", lambda: {"voice": {"configured": True}}
    )
    job = studio.post(
        p + "/shots/" + d["shots"][0]["id"] + "/generate",
        json={"kind": "voice", "reference_id": a["id"]},
    )
    assert job.status_code == 202, job.text
    rights = p + "/assets/" + a["id"] + "/rights"
    r = studio.patch(
        rights,
        json={"expected_rights_version": 1, "rights": "Revoked", "consent": "Denied"},
    )
    assert r.status_code == 200, r.text
    assert (
        studio.patch(
            rights,
            json={
                "expected_rights_version": 1,
                "rights": "Studio",
                "consent": "Old consent",
            },
        ).status_code
        == 409
    )
    run_one(d["id"], job.json()["id"])
    assert "consent" in studio.get(p + "/jobs/" + job.json()["id"]).json()["error"]
    assert (
        studio.post(
            p + "/shots/" + d["shots"][0]["id"] + "/generate",
            json={"kind": "voice", "reference_id": a["id"]},
        ).status_code
        == 422
    )


def test_end_frame_video_job_keeps_two_distinct_anchors(studio, monkeypatch):
    from studio.jobs import run_one
    from studio.workers import inference

    doc = pilot(studio)
    path = "/api/projects/" + doc["id"]
    route = path + "/shots/" + doc["shots"][0]["id"] + "/generate"
    frames = []
    for color in ("red", "blue"):
        image = io.BytesIO()
        Image.new("RGB", (32, 32), color).save(image, "PNG")
        response = studio.post(
            path + "/assets",
            files={"file": (color + ".png", image.getvalue(), "image/png")},
        )
        response.raise_for_status()
        frames.append(response.json()["id"])
    payload = {
        "kind": "video",
        "reference_id": frames[0],
        "end_reference_id": frames[1],
    }
    caps = {"configured": True, "capabilities": []}
    monkeypatch.setattr(inference, "local_capabilities", lambda: {"video": caps})
    assert "Metal" in studio.post(route, json=payload).text
    caps["capabilities"].append("first_last_frame_to_video")
    for invalid in [
        {"end_reference_id": "unknown"},
        {"reference_id": None},
        {"kind": "image"},
        {"kind": "voice"},
    ]:
        assert studio.post(route, json=payload | invalid).status_code == 422
    # Resolve the opening from the saved shot, and freeze its identity in the job.
    current = studio.get(path).json()
    current["shots"][0]["keyframe_id"] = frames[0]
    studio.patch(
        path,
        json={"version": current["version"], "changes": {"shots": current["shots"]}},
    ).raise_for_status()
    response = studio.post(route, json=payload | {"reference_id": None})
    response.raise_for_status()
    job = response.json()
    assert job["ingredients"]["references"] == frames

    def generate(kind, prompt, output_path, *, reference, end_reference, **kwargs):
        assert kind == "video" and "starting image to the ending image" in prompt
        for frame, color in [(reference, (255, 0, 0)), (end_reference, (0, 0, 255))]:
            with Image.open(frame) as img:
                assert img.size == (32, 32) and img.getpixel((0, 0)) == color
        output_path.write_bytes(b"mocked video")
        return {"mode": "first_last_frame_to_video"}

    monkeypatch.setattr(inference, "generate_local", generate)
    run_one(doc["id"], job["id"])
    result = studio.get(path + "/jobs/" + job["id"]).json()
    assert result["status"] == "completed", result["error"]
    asset = next(
        a
        for a in studio.get(path).json()["assets"]
        if a["id"] == result["result"]["asset_id"]
    )
    assert asset["provenance"]["inputs"] == frames
    assert asset["provenance"]["frame_anchors"] == {
        "start": frames[0],
        "end": frames[1],
    }


def test_stale_job_recovery_preserves_revision(studio):
    from studio.jobs import mark, next_jobs, run_one

    d = pilot(studio)
    p = "/api/projects/" + d["id"]
    job = studio.post(p + "/renders", json={"mode": "preview"}).json()
    with storage.store().transaction() as c:
        row = storage.store().lookup(c, d["id"], job["id"])
        mark(c, row, "running", dict(row["data"], lease=0, owner="stopped-worker"))
    studio.patch(
        p, json={"version": 1, "changes": {"title": "Later cut"}}
    ).raise_for_status()
    assert (d["id"], job["id"]) in next_jobs()
    run_one(d["id"], job["id"])
    result = studio.get(p + "/jobs/" + job["id"]).json()
    assert result["status"] == "completed" and result["version"] == 1
