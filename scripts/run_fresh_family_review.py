"""Run the current production visual reviewer on every original MP4 in a frozen baseline."""

import argparse
import json
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import rescore_realism_baseline as checkpoints
from scripts import rescore_tracked_handoffs as tracked_run
from scripts import run_realism_baseline as baseline
from studio.providers.connectors import ProviderError
from studio.workers import frame_review, realism_baseline, tracked_review

KIND = "fresh-family-review"


def _source(source, case, manifest):
    directory = source / "cases" / case["id"]
    original = baseline._verify_generation(
        directory, case["id"], manifest["source_manifest_sha256"]
    )
    if original["sha256"] != case["video_sha256"] or (
        baseline._sha(directory / "generation" / "metadata.json")
        != case["generation_receipt_sha256"]
    ):
        raise ValueError(f"Original generation changed for {case['id']}.")
    return directory / "generation" / "take.mp4"


def _manifest(source, output, resume):
    if resume:
        previous_run = baseline._load(output / "manifest.json")
        run_id = str(UUID(previous_run["run_id"]))
        started_at = previous_run["started_at"]
    else:
        run_id, started_at = str(uuid4()), baseline._now()
    original = baseline._load(source / "manifest.json")
    source_digest = baseline._sha(source / "manifest.json")
    terminal = tracked_run._terminal(source, source_digest)
    ids = [case["id"] for case in original["scenarios"]]
    if (
        not ids
        or len(set(ids)) != len(ids)
        or set(ids) != set(terminal)
        or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", key) for key in ids)
    ):
        raise ValueError("Invalid or incomplete original scenario inventory.")
    model, digest = frame_review._vision_model()
    # A weight change would confound the paired comparison with production's prior scores.
    previous = original["configuration"]["reviewer"]
    if (model, digest) != (previous["model"], previous["model_digest"]):
        raise ValueError("The recorded baseline vision model and weights are required.")
    files = [
        Path(__file__),
        Path(realism_baseline.__file__),
        Path(checkpoints.__file__),
        Path(baseline.__file__),
        Path(tracked_run.__file__),
    ]
    workers = Path(frame_review.__file__).parent
    files.extend(
        workers / name
        for name in (
            "frame_review.py",
            "action_review.py",
            "family_review.py",
            "temporal_stability.py",
            "temporal_visibility.py",
            "media_io.py",
            "shot_repair.py",
            "tracked_review.py",
            "grip_review.py",
            "handoff_tracking.py",
            "handoff_events.py",
            "handoff_visibility.py",
        )
    )
    tracking = realism_baseline._cup_tracking_profile()
    cases = []
    for case in original["scenarios"]:
        directory = source / "cases" / case["id"]
        generation = baseline._verify_generation(directory, case["id"], source_digest)
        needs_cup_tracks = (
            case["family"] == "Human articulation"
            and realism_baseline.describes_handoff(
                {"title": "", "description": case["prompt"]}, case["cue"]
            )
            and tracked_review.is_cup_brief(case["prompt"] + "\n" + case["cue"])
        )
        if needs_cup_tracks and not tracking.get("cup_tracking_profile"):
            raise ValueError(
                "Provision native cup tracking before reviewing the handoff."
            )
        cases.append(
            dict(
                **case,
                needs_cup_tracks=needs_cup_tracks,
                video_sha256=generation["sha256"],
                generation_receipt_sha256=baseline._sha(
                    directory / "generation/metadata.json"
                ),
            )
        )
    return {
        "kind": KIND,
        "run_id": run_id,
        "started_at": started_at,
        "method": "fresh_full_review",
        "source_manifest_sha256": source_digest,
        "model": model,
        "model_digest": digest,
        "reviewer_revision": frame_review.REVIEW_REVISION,
        "window_frames": frame_review.WINDOW,
        "tracking": tracking,
        "decoder_versions": {
            tool: subprocess.check_output([tool, "-version"], text=True).splitlines()[0]
            for tool in ("ffmpeg", "ffprobe")
        },
        "implementation_sha256": {path.name: baseline._sha(path) for path in files},
        "scenarios": cases,
    }


def _validate(review, manifest, case):
    if (
        not review.get("visual_reviewed")
        or review.get("mode") != "visual"
        or (review["model"], review["model_digest"])
        != (manifest["model"], manifest["model_digest"])
        or review.get("revision") != manifest["reviewer_revision"]
        or "reused_window_signature" in review
        or "prior_handoff_evidence" in review
    ):
        raise ValueError(
            "Expected a fresh production review from the frozen configuration."
        )
    n = review["frame_count"]
    size = manifest["window_frames"]
    windows = review["windows"]
    if n < 1 or [(w["start_frame"], w["end_frame"]) for w in windows] != [
        (i, min(n - 1, i + size - 1)) for i in range(0, n, size)
    ]:
        raise ValueError(
            "Visual windows do not cover every decoded frame exactly once."
        )
    if case["needs_cup_tracks"]:
        evidence = review.get("handoff_evidence") or {}
        if "tracks" not in evidence:
            raise ValueError("Missing native tracking evidence for the cup transfer.")
        tracked_run._validate_tracks(
            evidence,
            review,
            case["video_sha256"],
            manifest["tracking"]["cup_tracking_profile"][1],
        )
    for name in ("action_evidence", "family_evidence", "visibility_evidence"):
        evidence = review.get(name) or {}
        if (
            not evidence
            or evidence.get("error")
            or (name == "family_evidence" and not evidence.get("comparison"))
        ):
            raise frame_review.InvalidWindow(f"Missing or incomplete {name}.")


def _process(source, output, case, manifest, digest):
    key = case["id"]
    path = _source(source, case, manifest)
    dest = output / "cases" / key / "review.json"
    record = {
        "manifest_sha256": digest,
        "case_id": key,
        "video_sha256": case["video_sha256"],
        "generation_receipt_sha256": case["generation_receipt_sha256"],
        "method": "fresh_full_review",
    }
    if dest.exists():
        saved = baseline._load(dest)
        if any(saved.get(k) != v for k, v in record.items()):
            raise ValueError(f"Orphaned fresh review for {key} belongs to another run.")
        _validate(saved["review"], manifest, case)
        return baseline._sha(dest)

    # No archived visual assessment, window, annotation, finding or score is an input.
    started = time.monotonic()
    for attempt in range(1, 4):
        try:
            review = realism_baseline.review(case, path)
            _validate(review, manifest, case)
            break
        except (ProviderError, frame_review.InvalidWindow):
            if attempt == 3:
                raise
            time.sleep(attempt)
    if baseline._sha(path) != case["video_sha256"]:
        raise ValueError(f"The source media changed during review of {key}.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    baseline._save(
        dest,
        dict(
            **record,
            reviewed_at=baseline._now(),
            review_seconds=time.monotonic() - started,
            attempts=attempt,
            review=review,
        ),
    )
    return baseline._sha(dest)


def run(source, output, **options):
    source, output = source.resolve(), output.resolve()
    if source == output or source in output.parents or output in source.parents:
        raise ValueError(
            "Select a separate output directory outside the source baseline."
        )
    return checkpoints.run_checkpoints(
        output,
        KIND,
        sources=lambda: _manifest(source, output, options.get("resume", False)),
        verify_source=lambda case, manifest: _source(source, case, manifest),
        process=lambda case, manifest, digest: _process(
            source, output, case, manifest, digest
        ),
        **options,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "resume", "stop", "status"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--limit", type=int, help="Stop after this many new completed clips."
    )
    args = parser.parse_args()
    try:
        if args.command in ("run", "resume"):
            if not args.source:
                parser.error("--source is required for run and resume.")
            interrupted = False

            def interrupt(signum, frame):
                nonlocal interrupted
                interrupted = True

            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, interrupt)
            result = run(
                args.source,
                args.output,
                resume=args.command == "resume",
                limit=args.limit,
                stopping=lambda: interrupted,
            )
        else:
            checkpoints._guard_output(args.output, KIND)
            result = (
                baseline.stop(args.output)
                if args.command == "stop"
                else baseline.status(args.output)
            )
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
    return int(result["status"] == "error")


if __name__ == "__main__":
    raise SystemExit(main())
