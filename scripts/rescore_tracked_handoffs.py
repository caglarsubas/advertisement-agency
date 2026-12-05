"""Re-evaluate hand-to-hand cup shots and preserve the verified prior review for other briefs."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import signal
import sqlite3
import sys

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import run_realism_baseline as baseline
from scripts import rescore_realism_baseline as prior_run
from studio import ingredients
from studio.workers import handoff_tracking, tracked_review


KIND = "tracked-handoff-rescore"


def _terminal(root, digest):
    with closing(
        sqlite3.connect((root / "run.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as conn:
        status = conn.execute(
            "SELECT manifest_sha256,status FROM control WHERE id=1"
        ).fetchone()
        entries = list(
            conn.execute("SELECT case_id,outcome,receipt_sha256 FROM terminal")
        )
    if status != (digest, "complete") or any(
        outcome != "reviewed" for _, outcome, _ in entries
    ):
        raise ValueError(f"Expected a completed review run at {root}.")
    return {key: checksum for key, _, checksum in entries}


def _manifest(source, prior, diagnostic_only):
    source_manifest = baseline._load(source / "manifest.json")
    old_manifest = baseline._load(prior / "manifest.json")
    src_digest = baseline._sha(source / "manifest.json")
    old_digest = baseline._sha(prior / "manifest.json")
    if (
        old_manifest.get("kind") != prior_run.KIND
        or old_manifest.get("source_manifest_sha256") != src_digest
    ):
        raise ValueError("Prior full-shot review must originate from this baseline.")
    source_receipts = _terminal(source, src_digest)
    old_receipts = _terminal(prior, old_digest)
    ids = [case["id"] for case in source_manifest["scenarios"]]
    old_sources = {
        case["id"]: case["source_review_sha256"] for case in old_manifest["scenarios"]
    }
    if (
        not ids
        or len(set(ids)) != len(ids)
        or set(ids) != set(source_receipts)
        or set(ids) != set(old_receipts)
        or len(old_sources) != len(old_manifest["scenarios"])
        or old_sources != source_receipts
        or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", key) for key in ids)
    ):
        raise ValueError(
            "Inconsistent or unsafe source scenario identifiers or receipt digests."
        )
    cases = []
    for case in source_manifest["scenarios"]:
        shot = {"title": "", "description": case["prompt"]}
        direction = case["prompt"] + "\n" + case["cue"]
        routed = ingredients.describes_handoff(
            shot, case["cue"]
        ) and tracked_review.is_cup_brief(direction)
        cases.append(
            dict(
                id=case["id"],
                family=case["family"],
                split=case["split"],
                run_tracker=routed,
                original_review_sha256=source_receipts[case["id"]],
                prior_review_sha256=old_receipts[case["id"]],
            )
        )
    implementations = (
        Path(__file__),
        Path(ingredients.__file__),
        Path(tracked_review.__file__),
        Path(handoff_tracking.__file__),
        Path(tracked_review.__file__).with_name("handoff_events.py"),
        Path(tracked_review.__file__).with_name("handoff_visibility.py"),
    )
    return dict(
        kind=KIND,
        diagnostic_only=diagnostic_only,
        composition_model={
            key: old_manifest["source_reviewer"][key]
            for key in ("model", "model_digest")
        },
        source_manifest_sha256=src_digest,
        prior_manifest_sha256=old_digest,
        tracking_configuration=handoff_tracking.tracking_configuration()
        if any(c["run_tracker"] for c in cases)
        else None,
        implementation_sha256={p.name: baseline._sha(p) for p in implementations},
        scenarios=cases,
    )


def _verify_source(source, prior, case, manifest):
    key = case["id"]
    directory = source / "cases" / key
    original = baseline._verify_terminal(
        directory, key, manifest["source_manifest_sha256"], "reviewed"
    )
    old_file = prior / "cases" / key / "review.json"
    if (
        original != case["original_review_sha256"]
        or baseline._sha(old_file) != case["prior_review_sha256"]
    ):
        raise ValueError(f"Prior or original receipt changed for {key}.")
    receipt = baseline._load(old_file)
    source_receipt = baseline._load(directory / "review.json")
    if (
        receipt["case_id"] != key
        or receipt["manifest_sha256"] != manifest["prior_manifest_sha256"]
        or receipt["video_sha256"] != source_receipt["video_sha256"]
        or receipt["source_review_sha256"] != original
        or receipt["review"]["timing_signature"]
        != source_receipt["review"]["timing_signature"]
        or receipt["review"]["picture_sha256"]
        != source_receipt["review"]["picture_sha256"]
    ):
        raise ValueError(
            f"Prior review is not bound to the original video and timeline for {key}."
        )
    return directory / "generation/take.mp4", receipt


def _validate_tracks(evidence, original, video_sha, configuration):
    tracks = evidence["tracks"]
    count = original["frame_count"]
    frames = tracks["frames"]
    if (
        tracks["source_sha256"] != video_sha
        or tracks["configuration"] != configuration
        or tracks["frame_count"] != count
        or [row["frame"] for row in frames] != list(range(count))
    ):
        raise ValueError(
            "Handoff tracks do not match the source video, configuration and native frame count."
        )
    if "frame_times" in original:
        expected = original["frame_times"]
    else:
        expected = [n / original["fps"] for n in range(count)]
    if len(expected) != count or any(
        abs(row["time_seconds"] - t) > 1e-5 for row, t in zip(frames, expected)
    ):
        raise ValueError(
            "Handoff tracking timestamps differ from the original native review."
        )


def _process(source, prior, output, case, manifest, digest):
    path, receipt = _verify_source(source, prior, case, manifest)
    old_review = receipt["review"]
    record = {
        "case_id": case["id"],
        "manifest_sha256": digest,
        "video_sha256": receipt["video_sha256"],
        "prior_review_sha256": case["prior_review_sha256"],
        "method": "tracked_cup_handoff"
        if case["run_tracker"]
        else "verified_prior_review",
    }
    dest = output / "cases" / case["id"] / "review.json"
    old_result = dest.exists()
    if old_result:
        saved = baseline._load(dest)
        if any(saved.get(k) != v for k, v in record.items()):
            raise ValueError(
                f"Recovered tracked-review receipt changed for {case['id']}."
            )
    revised = old_review
    if case["run_tracker"]:
        if not old_result:
            evidence = tracked_review.review_tracked_handoff(path)
        elif manifest["diagnostic_only"]:
            evidence = saved["diagnostic_handoff_evidence"]
        else:
            evidence = saved["review"]["handoff_evidence"]
        _validate_tracks(
            evidence,
            old_review,
            receipt["video_sha256"],
            manifest["tracking_configuration"],
        )
        framing = evidence.get("composition")
        if framing and any(
            framing.get(key) != value
            for key, value in manifest["composition_model"].items()
        ):
            raise ValueError(
                "Framing reviewer differs from the frozen baseline vision weights."
            )
        if manifest["diagnostic_only"]:
            record["diagnostic_handoff_evidence"] = evidence
        else:
            revised = tracked_review.merge_tracked_handoff(old_review, evidence)
    if old_result:
        if saved["review"] != revised:
            raise ValueError(
                f"Recovered review differs from its source and tracking evidence for {case['id']}."
            )
    else:
        dest.parent.mkdir(exist_ok=True, parents=True)
        baseline._save(
            dest, dict(**record, reviewed_at=baseline._now(), review=revised)
        )
    return baseline._sha(dest)


def run(source, prior, output, *, diagnostic_only=False, **options):
    source, prior, output = source.resolve(), prior.resolve(), output.resolve()
    if any(
        root == output or root in output.parents or output in root.parents
        for root in (source, prior)
    ):
        raise ValueError(
            "Choose a separate output directory outside the input studies."
        )
    return prior_run.run_checkpoints(
        output,
        KIND,
        sources=lambda: _manifest(source, prior, diagnostic_only),
        verify_source=lambda c, m: _verify_source(source, prior, c, m),
        process=lambda c, m, d: _process(source, prior, output, c, m, d),
        **options,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "resume", "stop", "status"))
    parser.add_argument(
        "--source", type=Path, help="Original generation and v4 review run."
    )
    parser.add_argument(
        "--prior", type=Path, help="Completed whole-shot rescore of that source run."
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, help="Stop after this many new receipts.")
    parser.add_argument(
        "--diagnostic-only",
        action="store_true",
        help="Record tracker evidence while preserving prior findings when controls did not qualify.",
    )
    args = parser.parse_args()
    try:
        if args.command in ("run", "resume"):
            if not args.source or not args.prior:
                parser.error("--source and --prior are required for run and resume.")
            interrupted = False

            def request_stop(sig, frame):
                nonlocal interrupted
                interrupted = True

            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, request_stop)
            result = run(
                args.source,
                args.prior,
                args.output,
                resume=args.command == "resume",
                diagnostic_only=args.diagnostic_only,
                limit=args.limit,
                stopping=lambda: interrupted,
            )
        else:
            if not (args.output / "manifest.json").exists():
                parser.error("No tracked rescore manifest at --output.")
            prior_run._guard_output(args.output, KIND)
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
