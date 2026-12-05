import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import run_realism_baseline as baseline
from scripts import rescore_realism_baseline as v5
from scripts import rescore_tracked_handoffs as tracked


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    original, prior, output = (
        tmp_path / name for name in ("original", "v5", "tracked")
    )
    reviewer_config = {"model": "test", "model_digest": "vision-sha", "revision": "v4"}

    def generate(case, movie, seed):
        data = case["id"].encode()
        movie.write_bytes(data)
        return {"seed": seed, "sha256": hashlib.sha256(data).hexdigest()}

    def review(case, movie):
        return dict(
            reviewer_config,
            frame_count=2,
            fps=16,
            findings=[],
            review_signature="first-review",
            picture_sha256=baseline._sha(movie),
            timing_signature="native-clock",
        )

    worker = SimpleNamespace(
        configuration=lambda: {"reviewer": reviewer_config},
        generate=generate,
        review=review,
        validate_generation=lambda *a: None,
        validate_review=lambda *a: None,
    )
    cases = [
        dict(id=key, family="action", split="development", prompt=prompt, cue=cue)
        for key, prompt, cue in [
            (
                "a",
                "One person takes the weight of a cup from another.",
                "Observe both hands.",
            ),
            ("b", "A person lifts a cup from the table.", "Observe one hand."),
            (
                "c",
                "One person takes the weight of a box from another.",
                "Observe both hands.",
            ),
        ]
    ]
    baseline.run(original, cases, worker)
    monkeypatch.setattr(
        v5.frame_review, "_vision_model", lambda: ("test", "vision-sha")
    )

    def revise(path, prior, **kwargs):
        return dict(
            prior,
            revision=v5.frame_review.SAVED_ACTION_REVISION,
            action_evidence={
                "status": "unverified",
                "sampled_frames": [0, 1],
                "observations": [{"frame": 0}, {"frame": 1}],
            },
        )

    monkeypatch.setattr(v5.frame_review, "rescore_saved_review", revise)
    v5.run(original, prior)
    calls = []
    cfg = {"model_revision": "stub1"}
    monkeypatch.setattr(tracked.handoff_tracking, "tracking_configuration", lambda: cfg)

    def tracks(path):
        assert isinstance(path, Path)
        calls.append(path.read_bytes().decode())
        return dict(
            revision="test",
            direction="Show the handoff.",
            status="unverified",
            findings=[],
            tracks={
                "source_sha256": baseline._sha(path),
                "frame_count": 2,
                "configuration": cfg,
                "frames": [
                    {"frame": 0, "time_seconds": 0},
                    {"frame": 1, "time_seconds": 1 / 16},
                ],
            },
        )

    monkeypatch.setattr(tracked.tracked_review, "review_tracked_handoff", tracks)
    return original, prior, output, calls


def test_route_persist_and_resume(inputs):
    source, prior, output, calls = inputs
    assert tracked.run(source, prior, output, limit=1)["status"] == "paused"
    assert tracked.run(source, prior, output, resume=True)["completed"] == 3
    assert calls == ["a"]
    for key in ("b", "c"):
        r = baseline._load(output / "cases" / key / "review.json")
        assert r["method"] == "verified_prior_review"
        assert (
            r["review"]
            == baseline._load(prior / "cases" / key / "review.json")["review"]
        )
    r = baseline._load(output / "cases" / "a" / "review.json")
    assert r["method"] == "tracked_cup_handoff"
    assert r["review"]["handoff_evidence"]["status"] == "unverified"
    (source / "cases" / "b" / "generation" / "take.mp4").write_bytes(b"replaced")
    with pytest.raises(ValueError, match="checkpoint mismatch"):
        tracked.run(source, prior, output, resume=True)


def test_failed_controls_only_record_diagnostic_evidence(inputs):
    source, prior, output, calls = inputs
    assert tracked.run(source, prior, output, diagnostic_only=True)["completed"] == 3
    r = baseline._load(output / "cases" / "a" / "review.json")
    assert r["diagnostic_handoff_evidence"]["status"] == "unverified"
    assert (
        r["review"] == baseline._load(prior / "cases" / "a" / "review.json")["review"]
    )
    assert calls == ["a"]
    with pytest.raises(ValueError, match="Frozen"):
        tracked.run(source, prior, output, resume=True)


def test_recovered_tracking_receipt_validates_native_timestamps(inputs, monkeypatch):
    source, prior, output, calls = inputs
    finish = baseline._finish

    def crash_before_commit(*args):
        raise KeyboardInterrupt()

    monkeypatch.setattr(baseline, "_finish", crash_before_commit)
    with pytest.raises(KeyboardInterrupt):
        tracked.run(source, prior, output)
    monkeypatch.setattr(baseline, "_finish", finish)
    path = output / "cases" / "a" / "review.json"
    saved = baseline._load(path)
    saved["review"]["handoff_evidence"]["tracks"]["frames"][1]["time_seconds"] = 0.0
    baseline._save(path, saved)
    result = tracked.run(source, prior, output, resume=True)
    assert result["status"] == "error" and "timestamps" in result["error"]
    assert calls == ["a"]


def test_composition_weights_match_the_prior_vision_reviewer(inputs, monkeypatch):
    source, prior, output, _ = inputs
    original = tracked.tracked_review.review_tracked_handoff

    def other_weights(path):
        evidence = original(path)
        evidence["composition"] = {"model": "test", "model_digest": "different-weights"}
        return evidence

    monkeypatch.setattr(tracked.tracked_review, "review_tracked_handoff", other_weights)
    result = tracked.run(source, prior, output)
    assert result["status"] == "error" and "vision weights" in result["error"]
    assert not (output / "cases" / "a" / "review.json").exists()
