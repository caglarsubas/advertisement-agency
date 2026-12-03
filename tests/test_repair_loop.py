import hashlib
import subprocess

import pytest
from fastapi.testclient import TestClient

from studio import jobs, repair_loop, storage
from studio.api import app


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("STUDIO_WORKER", "manual")
    monkeypatch.delenv("STUDIO_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(storage, "_instance", None)
    with TestClient(app) as client:
        doc = client.post(
            "/api/projects",
            json={"title": "Feedback", "template": "cafe", "duration": 10},
        ).json()
        yield client, doc
    storage.store().engine.dispose()


def start(project, **options):
    client, doc = project
    job = client.post(
        f"/api/projects/{doc['id']}/shots/service/repair-loop",
        json={"version": doc["version"], **options},
    )
    assert job.status_code == 202, job.text
    jid = job.json()["id"]
    return jid, f"/api/projects/{doc['id']}/jobs/{jid}"


def fixture_review(faults, seed, *, uncertain=0, critical=False):
    return dict(
        review_signature="same-rubric",
        timing_signature="fixture-10fps",
        duration_seconds=1.0,
        picture_sha256=str(seed),
        scene_signature={
            "method": "spatial-ycbcr-v1",
            "frame_indices": [0],
            "tiles": ["A" * 192],
        },
        frame_count=10,
        fps=10,
        width=160,
        height=90,
        affected_frames=faults,
        mistake_ratio=faults / 10,
        unassessed_frames=uncertain,
        findings=[
            dict(
                category="contact",
                severity="critical" if critical else "major",
                start_frame=0,
                end_frame=faults - 1,
                description="The grip disappears",
            )
        ]
        if faults
        else [],
    )


def stub_workers(monkeypatch, reviews):
    parents = []

    def generate(path, *, seed, parent, findings, **kw):
        parents.append((parent.read_text() if parent else None, findings))
        path.write_text(str(seed))
        return {"model": "fixture", "revision": "001", "uses_model": True}

    def review(path, **kw):
        kw["check_active"]()
        seed = int(path.read_text())
        return reviews(seed - 42)

    monkeypatch.setattr(repair_loop, "generate_candidate", generate)
    monkeypatch.setattr(repair_loop, "review_frames", review)
    return parents


def test_bounded_feedback_compares_best_and_preserves_shot(project, monkeypatch):
    client, doc = project
    parents = stub_workers(monkeypatch, lambda i: fixture_review([6, 4, 8, 2][i], i))
    jid, path = start(project)
    jobs.run_one(doc["id"], jid)
    job = client.get(path).json()
    assert job["status"] == "completed", job
    result = job["result"]
    assert result["stop_reason"] == "target_reached"
    assert result["best_iteration"] == 3 and result[
        "relative_reduction"
    ] == pytest.approx(2 / 3)
    assert parents[3][0] == "43" and parents[3][1] == result["history"][1]["findings"]
    assert [h["retained"] for h in result["history"]] == [True, True, False, True]
    assert client.get(job["files"]["best_video"]).content == b"45"
    assert client.get(job["files"]["report"]).json()["best_iteration"] == 3
    assert client.get(f"/api/projects/{doc['id']}").json()["shots"] == doc["shots"]
    assert (
        client.get(
            f"/api/projects/{doc['id']}/jobs?kind=repair-loop&shot_id=service"
        ).json()[0]["id"]
        == jid
    )
    jobs.run_one(doc["id"], jid)
    assert len(parents) == 4


@pytest.mark.parametrize(
    ("review", "attempts", "reason", "best"),
    [
        (lambda i: fixture_review(0, i), 0, "baseline_clear", 0),
        (lambda i: fixture_review(0, i, uncertain=1), 0, "review_inconclusive", 0),
        (lambda i: fixture_review(8 if not i else 1, 0), 10, "iteration_limit", 0),
        (
            lambda i: fixture_review(8 if not i else 2, i, critical=bool(i)),
            10,
            "iteration_limit",
            0,
        ),
        (
            lambda i: fixture_review(8 if not i else 1, i, uncertain=int(bool(i))),
            10,
            "iteration_limit",
            0,
        ),
    ],
)
def test_stops_and_rejects_false_improvement(
    project, monkeypatch, review, attempts, reason, best
):
    client, doc = project
    parents = stub_workers(monkeypatch, review)
    jid, path = start(project)
    jobs.run_one(doc["id"], jid)
    result = client.get(path).json()["result"]
    assert len(parents) == 1 + attempts
    assert result["best_iteration"] == best and result["stop_reason"] == reason


def test_reclaim_skips_interrupted_attempt_and_reuses_reviewed_parent(
    project, monkeypatch
):
    client, doc = project
    parents = stub_workers(monkeypatch, lambda i: fixture_review(6 if i == 0 else 1, i))
    jid, path = start(project, max_iterations=2)
    generate = repair_loop.generate_candidate

    def interrupt(path, **kwargs):
        if kwargs["seed"] == 43:
            raise KeyboardInterrupt()
        return generate(path, **kwargs)

    monkeypatch.setattr(repair_loop, "generate_candidate", interrupt)
    with pytest.raises(KeyboardInterrupt):
        jobs.run_one(doc["id"], jid)
    db = storage.store()
    with db.transaction() as c:
        row = db.lookup(c, doc["id"], jid)
        jobs.mark(c, row, "running", dict(row["data"], lease=0))
    jobs.run_one(doc["id"], jid)
    result = client.get(path).json()["result"]
    assert result["interrupted_iterations"] == [1]
    assert [h["iteration"] for h in result["history"]] == [0, 2]
    assert parents[-1][0] == "42"


def test_real_flash_repaired_and_audio_preserved(project, tmp_path):
    client, doc = project
    source = tmp_path / "flash.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=10:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=1",
            "-vf",
            "drawbox=color=white:t=fill:enable='eq(n,4)'",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
    )
    pid = doc["id"]
    item = client.post(
        f"/api/projects/{pid}/assets",
        files={"file": ("flash.mp4", source.read_bytes(), "video/mp4")},
    ).json()
    doc["version"] = client.get(f"/api/projects/{pid}").json()["version"]
    jid, path = start(project, mode="technical", source_asset_id=item["id"])
    jobs.run_one(pid, jid)
    job = client.get(path).json()
    assert job["status"] == "completed", job.get("error")
    result = job["result"]
    assert result["stop_reason"] == "target_reached"
    assert [h["affected_frames"] for h in result["history"]] == [1, 0]
    assert result["history"][0]["findings"][0]["start_frame"] == 4
    repaired = tmp_path / "best.mp4"
    repaired.write_bytes(client.get(job["files"]["best_video"]).content)

    def audio_hash(path):
        return hashlib.sha256(
            subprocess.check_output(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-i",
                    path,
                    "-map",
                    "0:a:0",
                    "-c",
                    "copy",
                    "-f",
                    "data",
                    "-",
                ]
            )
        ).digest()

    assert audio_hash(source) == audio_hash(repaired)
    assert result["asset_id"] != item["id"]


def test_bad_request_and_cancellation(project):
    client, doc = project
    url = f"/api/projects/{doc['id']}/shots/service/repair-loop"
    for params in (
        {"max_iterations": 11},
        {"target_reduction": 0},
        {"region": [0, 1, 1, 0]},
        {"source_asset_id": "missing"},
    ):
        assert (
            client.post(url, json={"version": doc["version"], **params}).status_code
            == 422
        )
    assert client.post(url, json={"version": doc["version"] + 1}).status_code == 409
    jid, path = start(project)
    assert client.post(path + "/cancel").status_code == 200
    jobs.run_one(doc["id"], jid)
    assert client.get(path).json()["status"] == "cancelled"


def test_invisible_reported_defect_cannot_earn_repair_credit(
    project, monkeypatch, tmp_path
):
    client, doc = project
    db = storage.store()
    file = tmp_path / "source.mp4"
    file.write_text("42")
    with db.transaction() as c:
        current = db.project(doc["id"], c)
        current["assets"].append(
            dict(
                id="source",
                name="source.mp4",
                media_type="video/mp4",
                sha256=db.blob(file),
                rights="Unreviewed",
                kind="video",
            )
        )
        doc["version"] = db.save(c, current, "Source", current["version"])["version"]
    monkeypatch.setattr(repair_loop, "_probe", lambda _: {"format": {"duration": 1}})

    def reports(i):
        review = fixture_review(0, i)
        return review

    parents = stub_workers(monkeypatch, reports)
    issue = dict(
        category="contact",
        start_frame=2,
        end_frame=4,
        severity="critical",
        description="Paper visible through fingers",
    )
    jid, path = start(
        project, source_asset_id="source", confirmed_findings=[issue], max_iterations=2
    )
    assert (
        start(
            project,
            source_asset_id="source",
            confirmed_findings=[issue],
            max_iterations=2,
        )[0]
        == jid
    )
    jobs.run_one(doc["id"], jid)
    result = client.get(path).json()["result"]
    assert len(parents) == 2 and parents[1][0] == "42"
    assert parents[0][1][0]["origin"] == "editor"
    assert result["verification_gaps"] == [issue]
    assert (
        result["stop_reason"] == "iteration_limit" and result["relative_reduction"] == 0
    )
    assert result["history"][0]["machine_affected_frames"] == 0
    assert result["baseline_ratio"] == 0.3 and result["asset_id"] == "source"


def test_rejects_incomparable_reviewer_and_keeps_baseline(project, monkeypatch):
    client, doc = project

    def review(i):
        r = fixture_review(5 - i, i)
        r["review_signature"] = str(i)
        return r

    stub_workers(monkeypatch, review)
    jid, path = start(project)
    jobs.run_one(doc["id"], jid)
    job = client.get(path).json()
    assert job["status"] == "failed" and "cannot be compared" in job["error"]
    assert job["result"]["best_iteration"] == 0
    assert client.get(job["files"]["best_video"]).content == b"42"


def test_critical_downgrade_is_not_a_new_major_defect(project, monkeypatch):
    client, doc = project
    stub_workers(
        monkeypatch, lambda i: fixture_review(6 if i == 0 else 2, i, critical=(i == 0))
    )
    jid, path = start(project)
    jobs.run_one(doc["id"], jid)
    result = client.get(path).json()["result"]
    assert result["best_iteration"] == 1 and result["stop_reason"] == "target_reached"


def test_scene_replacement_cannot_buy_a_lower_score(project, monkeypatch):
    import json
    from pathlib import Path

    client, doc = project
    signatures = json.loads(
        (Path(__file__).parent / "fixtures/cafe-scene-signatures.json").read_text()
    )

    def review(i):
        r = fixture_review(8 if not i else 0, i)
        r["scene_signature"] = signatures["original" if not i else "wrong_scene"][
            "signature"
        ]
        return r

    stub_workers(monkeypatch, review)
    jid, path = start(project, max_iterations=1)
    jobs.run_one(doc["id"], jid)
    job = client.get(path).json()
    assert job["status"] == "completed", job["error"]
    result = job["result"]
    assert result["stop_reason"] == "iteration_limit" and result["best_iteration"] == 0
    assert result["history"][1]["scene_comparison"]["requires_review"]


def test_review_retry_uses_saved_take_without_regeneration(project, monkeypatch):
    client, doc = project
    parents = stub_workers(monkeypatch, lambda i: fixture_review(0, i))
    review = repair_loop.review_frames
    calls = []

    def transient(path, **kwargs):
        calls.append(path)
        if len(calls) == 1:
            raise repair_loop.ProviderError("Temporary disconnect")
        return review(path, **kwargs)

    monkeypatch.setattr(repair_loop, "review_frames", transient)
    jid, path = start(project)
    jobs.run_one(doc["id"], jid)
    result = client.get(path).json()["result"]
    assert len(parents) == 1 and calls[0] == calls[1]
    assert result["history"][0]["review_retries"] == 1


def test_resume_review_after_failure_reuses_baseline_and_budget(project, monkeypatch):
    client, doc = project
    parents = stub_workers(monkeypatch, lambda i: fixture_review(0, i))
    review = repair_loop.review_frames

    def unavailable(*args, **kwargs):
        raise repair_loop.ProviderError("Reviewer disconnected")

    monkeypatch.setattr(repair_loop, "review_frames", unavailable)
    jid, path = start(project)
    jobs.run_one(doc["id"], jid)
    assert client.get(path).json()["can_retry_review"]
    assert client.post(path + "/retry-review").status_code == 202
    monkeypatch.setattr(repair_loop, "review_frames", review)
    jobs.run_one(doc["id"], jid)
    result = client.get(path).json()
    assert (
        result["status"] == "completed"
        and result["result"]["stop_reason"] == "baseline_clear"
    )
    assert len(parents) == 1 and result["result"]["interrupted_iterations"] == []
