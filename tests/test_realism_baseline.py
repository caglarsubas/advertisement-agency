import hashlib
import threading

import pytest

from scripts import run_realism_baseline as runner


CASES = [
    {
        "id": f"case-{i}",
        "family": "support",
        "split": "development",
        "prompt": f"take {i}",
        "cue": "a visible support",
    }
    for i in range(3)
]


class Worker:
    def __init__(self):
        self.takes = []
        self.grades = []

    def configuration(self):
        return {"reviewer": "stable", "generator": "local"}

    def validate_generation(self, config, metadata):
        assert config["generator"] == metadata["generator"]

    def validate_review(self, config, result):
        if config["reviewer"] != result["reviewer"]:
            raise ValueError("Changed reviewer")

    def generate(self, case, destination, seed):
        self.takes.append(case["id"])
        destination.write_bytes(f"take {seed}".encode())
        return {
            "generator": "local",
            "seed": seed,
            "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        }

    def review(self, case, movie):
        assert movie.read_bytes()
        self.grades.append(case["id"])
        return {"seconds": 5, "verdict": "unverified", "reviewer": "stable"}


def test_stop_between_every_case_and_single_writer(tmp_path):
    worker = Worker()
    entered, release = threading.Event(), threading.Event()
    review = worker.review

    def wait_for_stop(case, movie):
        entered.set()
        assert release.wait(timeout=5)
        return review(case, movie)

    worker.review = wait_for_stop
    job = threading.Thread(target=runner.run, args=(tmp_path, CASES, worker))
    job.start()
    try:
        assert entered.wait(timeout=5)
        assert runner.status(tmp_path)["stage"] == "review"
        assert runner.stop(tmp_path)["stop_requested"]
        with pytest.raises(ValueError, match="already owns"):
            runner.run(tmp_path, CASES, worker, resume=True)
    finally:
        release.set()
        job.join(timeout=5)
    partial = runner.status(tmp_path)
    assert (partial["completed"], partial["status"]) == (1, "paused")
    assert (tmp_path / "cases/case-0/review.json").exists()
    assert not (tmp_path / "cases/case-1").exists()
    assert runner.run(tmp_path, CASES, worker, resume=True, limit=1)["completed"] == 2
    assert runner.run(tmp_path, CASES, worker, resume=True)["status"] == "complete"
    assert worker.takes == worker.grades == ["case-0", "case-1", "case-2"]


def test_interrupted_review_recovers_existing_video(tmp_path):
    worker = Worker()
    review = worker.review

    def crash(case, movie):
        raise KeyboardInterrupt()

    worker.review = crash
    with pytest.raises(KeyboardInterrupt):
        runner.run(tmp_path, CASES, worker)
    assert runner.status(tmp_path)["status"] == "interrupted"
    assert (tmp_path / "cases/case-0/generation/metadata.json").exists()
    worker.review = review
    assert runner.run(tmp_path, CASES, worker, resume=True)["reviewed"] == len(CASES)
    assert worker.takes == worker.grades


def test_explicit_worker_failure_disposition_and_configuration_guard(tmp_path):
    worker = Worker()
    review = worker.review

    def fail(case, movie):
        raise RuntimeError("reviewer unavailable")

    worker.review = fail
    first = runner.run(tmp_path, CASES, worker)
    assert (first["completed"], first["current_case"], first["status"]) == (
        0,
        "case-0",
        "error",
    )
    with pytest.raises(ValueError, match="Frozen catalog"):
        runner.run(tmp_path, CASES[::-1], worker, resume=True)
    worker.review = review
    last = runner.run(tmp_path, CASES, worker, resume=True, skip_failed=True)
    assert (last["completed"], last["failed"], last["reviewed"]) == (3, 1, 2)
    assert (tmp_path / "cases/case-0/failure.json").exists()


def test_no_rerender_after_generation_or_terminal_tamper(tmp_path):
    worker = Worker()
    assert runner.run(tmp_path, CASES, worker, limit=1)["status"] == "paused"
    (tmp_path / "cases/case-0/generation/take.mp4").write_bytes(b"modified bytes")
    with pytest.raises(ValueError, match="Generation checkpoint mismatch"):
        runner.run(tmp_path, CASES, worker, resume=True)
    assert worker.takes == ["case-0"]


def test_crash_between_review_receipt_and_database_commit(tmp_path, monkeypatch):
    worker = Worker()
    finish = runner._finish

    def crash(*args):
        raise KeyboardInterrupt()

    monkeypatch.setattr(runner, "_finish", crash)
    with pytest.raises(KeyboardInterrupt):
        runner.run(tmp_path, CASES, worker)
    assert (tmp_path / "cases/case-0/review.json").exists()
    assert runner.status(tmp_path)["completed"] == 0
    monkeypatch.setattr(runner, "_finish", finish)
    assert runner.run(tmp_path, CASES, worker, resume=True)["reviewed"] == 3
    assert worker.takes == worker.grades == [c["id"] for c in CASES]


def test_stop_during_initial_preflight_is_honored_at_first_boundary(tmp_path):
    worker = Worker()
    configuration = worker.configuration

    def configuring():
        assert runner.stop(tmp_path)["stop_requested"]
        return configuration()

    worker.configuration = configuring
    snapshot = runner.run(tmp_path, CASES, worker)
    assert (snapshot["status"], snapshot["completed"]) == ("paused", 0)
    assert not worker.takes
    worker.configuration = configuration
    assert runner.run(tmp_path, CASES, worker, resume=True)["reviewed"] == 3


def test_reviewer_drift_keeps_generation_checkpoint(tmp_path):
    worker = Worker()
    original = worker.review
    worker.review = lambda case, movie: {"reviewer": "unexpected-revision"}
    first = runner.run(tmp_path, CASES, worker)
    assert first["status"] == "error" and first["stage"] == "review"
    assert worker.takes == ["case-0"]
    assert not (tmp_path / "cases/case-0/review.json").exists()
    worker.review = original
    assert runner.run(tmp_path, CASES, worker, resume=True)["reviewed"] == 3
    assert worker.takes == ["case-0", "case-1", "case-2"]
