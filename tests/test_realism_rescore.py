import hashlib
from pathlib import Path

import pytest

from scripts import rescore_realism_baseline as rescore
from scripts import run_realism_baseline as baseline


class FixtureWorker:
    def configuration(self):
        return {
            "reviewer": {"model": "test", "model_digest": "weights", "revision": "v4"}
        }

    def generate(self, case, destination, seed):
        data = case["id"].encode()
        destination.write_bytes(data)
        return {"seed": seed, "sha256": hashlib.sha256(data).hexdigest()}

    def review(self, case, movie):
        return dict(
            self.configuration()["reviewer"],
            picture_sha256=baseline._sha(movie),
            timing_signature="timing",
        )

    def validate_generation(self, config, metadata):
        pass

    def validate_review(self, config, result):
        pass


@pytest.fixture
def study(tmp_path, monkeypatch):
    source, output = tmp_path / "source", tmp_path / "rescore"
    cases = [{"id": f"case-{n}"} for n in range(2)]
    baseline.run(source, cases, FixtureWorker())
    calls = []

    def recheck(movie, prior, *, expected_video_sha256):
        assert baseline._sha(movie) == expected_video_sha256
        calls.append(movie.parents[1].name)
        return dict(
            prior,
            revision=rescore.frame_review.SAVED_ACTION_REVISION,
            action_evidence={
                "status": "unverified",
                "sampled_frames": [0, 1, 2],
                "observations": [
                    {"frame": n, "visibility": "unreadable"} for n in range(3)
                ],
            },
        )

    monkeypatch.setattr(
        rescore.frame_review, "_vision_model", lambda: ("test", "weights")
    )
    monkeypatch.setattr(rescore.frame_review, "rescore_saved_review", recheck)
    return source, output, calls


def test_rescore_reuses_exact_source_and_recovers_checkpoint(study, monkeypatch):
    source, output, calls = study
    fingerprint = {p: baseline._sha(p) for p in source.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="separate output"):
        rescore.run(source, source)
    with pytest.raises(ValueError, match="different run"):
        rescore._guard_output(source)
    assert rescore.run(source, output, limit=1)["status"] == "paused"
    finish = baseline._finish

    def interrupt(*args):
        raise KeyboardInterrupt()

    monkeypatch.setattr(baseline, "_finish", interrupt)
    with pytest.raises(KeyboardInterrupt):
        rescore.run(source, output, resume=True)
    assert baseline.status(output)["status"] == "interrupted"
    monkeypatch.setattr(baseline, "_finish", finish)
    assert rescore.run(source, output, resume=True)["completed"] == 2
    assert calls == ["case-0", "case-1"]
    assert fingerprint == {
        p: baseline._sha(p) for p in source.rglob("*") if p.is_file()
    }
    receipt = baseline._load(output / "cases/case-1/review.json")
    assert receipt["source_review_sha256"] == baseline._sha(
        source / "cases/case-1/review.json"
    )
    assert receipt["video_sha256"] == baseline._sha(
        source / "cases/case-1/generation/take.mp4"
    )


def test_rescore_rejects_source_drift_and_retries_unusable_assessment(
    study, monkeypatch
):
    source, output, calls = study
    good = rescore.frame_review.rescore_saved_review
    attempts = []

    def flaky(path: Path, prior, **kwargs):
        attempts.append(path)
        result = good(path, prior, **kwargs)
        if len(attempts) == 1:
            result["action_evidence"] = {
                "status": "unverified",
                "sampled_frames": [0],
                "error": "invalid",
            }
        return result

    monkeypatch.setattr(rescore.time, "sleep", lambda _: None)
    monkeypatch.setattr(rescore.frame_review, "rescore_saved_review", flaky)
    assert rescore.run(source, output, limit=1)["status"] == "paused"
    assert len(attempts) == 2
    assert baseline._load(output / "cases/case-0/review.json")["attempts"] == 2
    (source / "cases/case-0/review.json").write_text("{}")
    with pytest.raises(ValueError, match="checkpoint mismatch"):
        rescore.run(source, output, resume=True)
    assert len(attempts) == 2
