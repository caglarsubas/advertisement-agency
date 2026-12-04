"""Print local baseline acquisition progress from published scenario receipts."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path


COLUMNS = ("Assigned", "Generated", "Reviewed", "Failed", "Pending")


def _receipt(path, case_id, digest):
    if not path.is_file():
        return None
    receipt = json.loads(path.read_bytes())
    if (
        not isinstance(receipt, dict)
        or receipt.get("case_id") != case_id
        or receipt.get("manifest_sha256") != digest
    ):
        raise ValueError(f"Receipt does not match this run: {case_id}/{path.name}")
    return receipt


def progress(root):
    raw = (root / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    cases = manifest.get("scenarios") if isinstance(manifest, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("Expected a run manifest with assigned scenarios.")
    digest = hashlib.sha256(raw).hexdigest()
    seen = set()
    groups = {}
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("Expected a scenario record.")
        key = case.get("id")
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", key)
            or key in seen
        ):
            raise ValueError(f"Unsafe or duplicate scenario ID: {key!r}")
        seen.add(key)
        family, split = case.get("family"), case.get("split")
        if (
            not isinstance(family, str)
            or not family.strip()
            or split not in ("development", "holdout")
        ):
            raise ValueError(f"Invalid family or split for {key}.")
        base = root / "cases" / key
        # The worker publishes generation before review. Reading terminal receipts
        # first also gives consistent per-case counts while it is actively writing.
        reviewed = _receipt(base / "review.json", key, digest)
        failed = _receipt(base / "failure.json", key, digest)
        generated = _receipt(base / "generation" / "metadata.json", key, digest)
        if generated is not None and not (base / "generation" / "take.mp4").is_file():
            raise ValueError(f"Generated take is missing for {key}.")
        if reviewed is not None and (
            failed is not None
            or generated is None
            or reviewed.get("video_sha256") != generated.get("sha256")
            or not generated.get("sha256")
        ):
            raise ValueError(f"Conflicting completion receipts for {key}.")
        counts = groups.setdefault((split, family), Counter())
        counts.update(
            {
                "Assigned": 1,
                "Generated": generated is not None,
                "Reviewed": reviewed is not None,
                "Failed": failed is not None,
                "Pending": reviewed is None and failed is None,
            }
        )
    lines = [
        "# Local baseline acquisition",
        "",
        "Reviewed counts saved machine reviews. Pending includes generated takes awaiting review "
        "and retryable errors. Failed counts only recorded terminal failures.",
    ]
    for split in ("development", "holdout"):
        lines.extend(
            (
                "",
                f"## {split.title()}",
                "",
                "| Family | " + " | ".join(COLUMNS) + " |",
                "|---" * 6 + "|",
            )
        )
        totals = Counter()
        for (group_split, family), counts in groups.items():
            if group_split == split:
                label = " ".join(family.split()).replace("|", r"\|")
                lines.append(
                    f"| {label} | " + " | ".join(str(counts[c]) for c in COLUMNS) + " |"
                )
                totals.update(counts)
        lines.append(
            "| **Total** | " + " | ".join(str(totals[c]) for c in COLUMNS) + " |"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(progress(args.run_dir))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
