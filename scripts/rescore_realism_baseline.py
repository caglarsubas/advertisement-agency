"""Rescore the original MP4s of a completed baseline with the production action reviewer."""

import argparse
from contextlib import closing
from pathlib import Path
import json
import re
import signal
import sqlite3
import sys
import time

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import run_realism_baseline as baseline
from studio.providers.connectors import ProviderError
from studio.workers import frame_review


KIND = "saved-visual-review-rescore"


def _sources(source):
    manifest = baseline._load(source / "manifest.json")
    digest = baseline._sha(source / "manifest.json")
    with closing(
        sqlite3.connect((source / "run.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as db:
        control = db.execute(
            "SELECT manifest_sha256,status FROM control WHERE id=1"
        ).fetchone()
        terminal = {
            case_id: checksum
            for case_id, outcome, checksum in db.execute("SELECT * FROM terminal")
            if outcome == "reviewed"
        }
    if control != (digest, "complete"):
        raise ValueError(
            "The source baseline must be complete and match its frozen manifest."
        )
    ids = [case["id"] for case in manifest["scenarios"]]
    if (
        not ids
        or len(set(ids)) != len(ids)
        or set(ids) != set(terminal)
        or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", key) for key in ids)
    ):
        raise ValueError(
            "Expected one successfully reviewed source receipt per scenario."
        )
    original = manifest["configuration"]["reviewer"]
    model, weights = frame_review._vision_model()
    if model != original["model"] or weights != original["model_digest"]:
        raise ValueError(
            "The current reviewer weights must match the original baseline."
        )
    return {
        "kind": KIND,
        "source_manifest_sha256": digest,
        "source_reviewer": original,
        "reviewer_revision": frame_review.SAVED_ACTION_REVISION,
        "method": "Reuse verified visual windows and run a fresh shot-wide pixel review.",
        "implementation_sha256": {
            name: baseline._sha(Path(frame_review.__file__).with_name(name))
            for name in ("frame_review.py", "action_review.py")
        },
        "scenarios": [
            {"id": case_id, "source_review_sha256": terminal[case_id]}
            for case_id in ids
        ],
    }


def _source_receipt(source, case, manifest):
    key = case["id"]
    directory = source / "cases" / key
    digest = baseline._verify_terminal(
        directory, key, manifest["source_manifest_sha256"], "reviewed"
    )
    if digest != case["source_review_sha256"]:
        raise ValueError(f"Original review checkpoint changed for {key}.")
    receipt = baseline._load(directory / "review.json")
    if any(
        receipt["review"].get(k) != v for k, v in manifest["source_reviewer"].items()
    ):
        raise ValueError(f"Source reviewer configuration mismatch for {key}.")
    return receipt, directory / "generation/take.mp4"


def _validate_result(result, manifest, prior):
    if (
        result.get("revision") != manifest["reviewer_revision"]
        or result.get("model_digest") != prior["model_digest"]
        or result.get("picture_sha256") != prior["picture_sha256"]
        or result.get("timing_signature") != prior["timing_signature"]
    ):
        raise ValueError(
            "Fresh review revision, weights or source evidence differs from the manifest."
        )
    evidence = result.get("action_evidence") or {}
    if (
        evidence.get("status") not in {"supported", "missing", "unverified"}
        or not evidence.get("sampled_frames")
        or evidence.get("error")
        or not evidence.get("observations")
    ):
        raise frame_review.InvalidWindow("The fresh full-shot assessment is missing.")


def _process(source, output, case, manifest, digest):
    key = case["id"]
    original, movie = _source_receipt(source, case, manifest)
    dest = output / "cases" / key / "review.json"
    binding = {
        "manifest_sha256": digest,
        "case_id": key,
        "source_review_sha256": case["source_review_sha256"],
        "video_sha256": original["video_sha256"],
    }
    if dest.is_file():
        receipt = baseline._load(dest)
        if any(receipt.get(k) != v for k, v in binding.items()):
            raise ValueError(f"Recovered rescore receipt mismatch for {key}.")
        _validate_result(receipt["review"], manifest, original["review"])
        return baseline._sha(dest)

    started = time.monotonic()
    for attempt in range(1, 4):
        try:
            result = frame_review.rescore_saved_review(
                movie,
                original["review"],
                expected_video_sha256=original["video_sha256"],
            )
            _validate_result(result, manifest, original["review"])
            break
        except (ProviderError, frame_review.InvalidWindow):
            if attempt == 3:
                raise
            time.sleep(attempt)
    dest.parent.mkdir(parents=True, exist_ok=True)
    baseline._save(
        dest,
        {
            **binding,
            "reviewed_at": baseline._now(),
            "review_seconds": time.monotonic() - started,
            "attempts": attempt,
            "review": result,
        },
    )
    return baseline._sha(dest)


def _guard_output(output, kind=KIND):
    file = output / "manifest.json"
    if file.exists() and baseline._load(file).get("kind") != kind:
        raise ValueError("This destination belongs to a different run.")


def run(source, output, *, resume=False, stopping=lambda: False, limit=None):
    source, output = source.resolve(), output.resolve()
    if source == output or source in output.parents or output in source.parents:
        raise ValueError(
            "Choose a separate output directory outside the source baseline."
        )
    return run_checkpoints(
        output,
        KIND,
        sources=lambda: _sources(source),
        verify_source=lambda case, manifest: _source_receipt(source, case, manifest),
        process=lambda case, manifest, digest: _process(
            source, output, case, manifest, digest
        ),
        resume=resume,
        stopping=stopping,
        limit=limit,
    )


def run_checkpoints(
    output,
    kind,
    *,
    sources,
    verify_source,
    process,
    resume=False,
    stopping=lambda: False,
    limit=None,
):
    """Persist one immutable review receipt per case, with safe stops and crash recovery."""
    if limit is not None and limit <= 0:
        raise ValueError("Limit must be positive.")
    _guard_output(output, kind)
    output.mkdir(exist_ok=True, parents=True)
    with (
        baseline._locked(output),
        closing(baseline._db(output, create=not resume)) as conn,
    ):
        baseline._init(conn)
        last_stop = (
            conn.execute("SELECT coalesce(max(seq),0) FROM stop_requests").fetchone()[0]
            if resume
            else 0
        )
        manifest = sources()
        digest, _ = baseline._bind(output, conn, manifest, resume)
        with conn:
            conn.execute(
                "UPDATE control SET stop_requested=EXISTS(SELECT 1 FROM stop_requests WHERE seq>?)",
                (last_stop,),
            )
        old = dict(conn.execute("SELECT case_id,receipt_sha256 FROM terminal"))
        for case in manifest["scenarios"]:
            if case["id"] in old:
                # The original checkpoint and the revised receipt must still bind the same bytes.
                saved = output / "cases" / case["id"] / "review.json"
                if not saved.is_file() or baseline._sha(saved) != old[case["id"]]:
                    raise ValueError(
                        f"Completed rescore receipt changed for {case['id']}."
                    )
                verify_source(case, manifest)
        count = 0
        for case in manifest["scenarios"]:
            key = case["id"]
            if key in old:
                continue
            if not baseline._claim(
                conn,
                key,
                stopping() or (limit is not None and count >= limit),
                stage="review",
            ):
                return baseline._snapshot(conn)
            started = time.monotonic()
            try:
                checksum = process(case, manifest, digest)
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"[:1800]
                with conn:
                    conn.execute(
                        "INSERT INTO errors VALUES (?,?,?,?,?)",
                        (
                            key,
                            "review",
                            message,
                            time.monotonic() - started,
                            baseline._now(),
                        ),
                    )
                    conn.execute(
                        "UPDATE control SET status='error',error=?,updated_at=? WHERE id=1",
                        (message, baseline._now()),
                    )
                return baseline._snapshot(conn)
            baseline._finish(conn, key, "reviewed", checksum)
            count += 1
        with conn:
            conn.execute(
                "UPDATE control SET status='complete',stop_requested=0,current_case=NULL,stage=NULL,error=NULL,updated_at=? WHERE id=1",
                (baseline._now(),),
            )
        return baseline._snapshot(conn)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "resume", "stop", "status"))
    parser.add_argument(
        "--source", type=Path, help="Completed source baseline for run/resume."
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--limit", type=int, help="Stop at a checkpoint after this many new results."
    )
    args = parser.parse_args()
    try:
        if args.command in ("run", "resume"):
            if not args.source:
                parser.error("--source is required for run and resume.")
            interrupted = False

            def request_stop(signum, frame):
                nonlocal interrupted
                interrupted = True

            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, request_stop)
            result = run(
                args.source,
                args.output,
                resume=args.command == "resume",
                stopping=lambda: interrupted,
                limit=args.limit,
            )
        else:
            if not (args.output / "manifest.json").exists():
                parser.error("No rescore manifest at --output.")
            _guard_output(args.output)
            result = (
                baseline.stop(args.output)
                if args.command == "stop"
                else baseline.status(args.output)
            )
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
    return 1 if result["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
