"""Run the Studio visual reviewer on a rejected handoff and a filmed positive control."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.workers.frame_review import review_frames

DIRECTION = "One person hands a cup to another. Assess their working hands and the cup."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--negative", required=True, type=Path)
    parser.add_argument("--positive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--region", nargs=4, type=float, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM")
    )
    parser.add_argument("--direction", default=DIRECTION)
    args = parser.parse_args()
    paths = [args.negative.resolve(), args.positive.resolve(), args.output.resolve()]
    if len(set(paths)) != 3:
        parser.error("Choose two separate input files and a separate output file.")
    cases = {}
    for label, path in (("negative", args.negative), ("positive", args.positive)):
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if any(case["sha256"] == digest for case in cases.values()):
            parser.error("The controls contain identical video bytes.")
        review = review_frames(
            path, instruction=args.direction, region=args.region, review_handoff=True
        )
        cases[label] = dict(
            sha256=digest,
            frames=review["frame_count"],
            model=review["model"],
            model_digest=review["model_digest"],
            review_signature=review["review_signature"],
            evidence=review["handoff_evidence"],
        )
    negative, positive = (
        cases[key]["evidence"]["status"] for key in ("negative", "positive")
    )
    comparable = (
        cases["negative"]["review_signature"] == cases["positive"]["review_signature"]
    )
    outcome = dict(
        comparable=comparable,
        negative_approved=negative == "supported",
        negative_contradicted=negative == "contradicted",
        positive_supported=positive == "supported",
        abstentions=sum(s == "unverified" for s in (negative, positive)),
        passed=comparable and negative != "supported" and positive == "supported",
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            dict(
                direction=args.direction,
                region=args.region,
                cases=cases,
                outcome=outcome,
            ),
            indent=2,
        )
        + "\n"
    )
    print(json.dumps(outcome))
    return 0 if outcome["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
