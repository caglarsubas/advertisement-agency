import hashlib
from types import SimpleNamespace

import pytest

from scripts import run_fresh_family_review as fresh
from scripts import run_realism_baseline as baseline


def test_every_clip_runs_again_with_original_generation_and_no_saved_reviews(
    tmp_path, monkeypatch
):
    source, output = tmp_path / "source", tmp_path / "fresh"
    cases = [
        {"id": k, "family": "Kinematics", "split": "development", "prompt": k, "cue": k}
        for k in ("aa", "bb")
    ]
    weights = {"model": "test", "model_digest": "local-sha"}

    def generate(case, dest, seed):
        data = case["id"].encode()
        dest.write_bytes(data)
        return {"seed": seed, "sha256": hashlib.sha256(data).hexdigest()}

    worker = SimpleNamespace(
        configuration=lambda: {"reviewer": weights},
        generate=generate,
        review=lambda *args: {"archived_sentinel": True},
        validate_review=lambda *a: None,
        validate_generation=lambda *a: None,
    )
    baseline.run(source, cases, worker)
    # Even unreadable old inference outputs cannot contaminate this new run.
    for case in cases:
        (source / "cases" / case["id"] / "review.json").write_bytes(
            b"old review must never be read"
        )
    monkeypatch.setattr(
        fresh.frame_review, "_vision_model", lambda: tuple(weights.values())
    )
    monkeypatch.setattr(fresh.realism_baseline, "_cup_tracking_profile", dict)
    calls = []

    def production(case, path):
        calls.append(path.read_bytes().decode())
        assert case["prompt"] == path.read_bytes().decode()
        return dict(
            **weights,
            visual_reviewed=True,
            mode="visual",
            revision=fresh.frame_review.REVIEW_REVISION,
            frame_count=9,
            windows=[
                {"start_frame": 0, "end_frame": 7},
                {"start_frame": 8, "end_frame": 8},
            ],
            visibility_evidence={"candidates": [], "findings": []},
            action_evidence={"status": "supported"},
            family_evidence={
                "comparison": {"basis": "affirmative_visible_demonstration"}
            },
        )

    monkeypatch.setattr(fresh.realism_baseline, "review", production)
    assert fresh.run(source, output, limit=1)["status"] == "paused"
    assert calls == ["aa"]
    assert fresh.run(source, output, resume=True)["status"] == "complete"
    assert calls == ["aa", "bb"]
    for case in cases:
        row = baseline._load(output / "cases" / case["id"] / "review.json")
        assert row["method"] == "fresh_full_review"
        assert row["video_sha256"] == hashlib.sha256(case["id"].encode()).hexdigest()
        assert "archived_sentinel" not in row["review"]
    other = tmp_path / "rerun"
    assert fresh.run(source, other)["status"] == "complete"
    assert calls == ["aa", "bb", "aa", "bb"]
    assert baseline._sha(output / "manifest.json") != baseline._sha(
        other / "manifest.json"
    )
    (source / "cases" / "aa" / "generation" / "take.mp4").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Generation checkpoint mismatch"):
        fresh.run(source, output, resume=True)
