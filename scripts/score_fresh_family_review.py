"""Compare fresh full reviews with frozen, source-checked primary-issue adjudications."""

import argparse
import csv
import hashlib
import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from html import escape
from pathlib import Path


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_text())


def read_csv(path):
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path, rows):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def verify(condition, message):
    if not condition:
        raise ValueError(message)


def terminal_receipts(fresh, manifest_sha):
    uri = (fresh / "run.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        control = db.execute("SELECT status, manifest_sha256 FROM control").fetchone()
        verify(control == ("complete", manifest_sha), "The fresh run must be complete.")
        entries = db.execute(
            "SELECT case_id, outcome, receipt_sha256 FROM terminal"
        ).fetchall()
    verify(
        all(outcome == "reviewed" for _, outcome, _ in entries), "A review is missing."
    )
    return {key: digest for key, _, digest in entries}


def aggregate(group, name, rows):
    change = Counter(row["change"] for row in rows)
    failures = sum(row["failure"] for row in rows)
    matched = change["recovered"] + change["retained"]
    return {
        "group": group,
        "name": name,
        "clips": len(rows),
        "documented_failures": failures,
        "prior_matches": change["retained"] + change["regressed"],
        "fresh_matches": matched,
        "recovered": change["recovered"],
        "regressed": change["regressed"],
        "still_missed": change["still missed"],
        "remaining": failures - matched,
    }


def compare(project, prior, fresh, output):
    protocol = read_json(output / "evaluation-protocol.json")
    for source, digest in protocol["source_hashes"].items():
        verify(sha(project / source) == digest, f"Frozen source changed: {source}")
    verify(
        sha(prior) in protocol["source_hashes"].values(), "Unfrozen comparison table."
    )
    references = read_csv(prior)
    explicit_misses = set()
    for name in protocol["source_hashes"]:
        if Path(name).name == "scenario-scorecard.csv":
            explicit_misses = {
                row["id"]
                for row in read_csv(project / name)
                if row["matching_response"] == "Missed"
            }
    mechanisms_path = output / "miss-analysis.csv"
    mechanisms = (
        {row["id"]: row["mechanism"] for row in read_csv(mechanisms_path)}
        if mechanisms_path.exists()
        else {}
    )
    if mechanisms_path.exists():
        verify(
            set(mechanisms)
            == {r["id"] for r in references if r["present_match"] == "Uncaught"},
            "The previous miss inventory differs.",
        )
    decisions = read_json(output / "adjudications.json")
    manifest_sha = sha(fresh / "manifest.json")
    terminals = terminal_receipts(fresh, manifest_sha)
    keys = {r["id"] for r in references}
    verify(keys == set(terminals) == set(decisions), "Case sets differ.")
    verify(
        len(keys) == len(references) == protocol["scope"]["total"], "Incomplete cohort."
    )
    rows = []
    for ref in references:
        key = ref["id"]
        receipt_path = fresh / "cases" / key / "review.json"
        source = (prior.parent / ref["source_mp4"]).resolve()
        receipt = read_json(receipt_path)
        decision = decisions[key]
        verify(
            sha(receipt_path) == terminals[key] == decision["receipt_sha256"],
            f"Stale adjudication: {key}",
        )
        verify(
            sha(source) == ref["source_video_sha256"] == receipt["video_sha256"],
            f"Wrong source: {key}",
        )
        verify(
            receipt["manifest_sha256"] == manifest_sha and receipt["case_id"] == key,
            f"Wrong receipt: {key}",
        )
        verify(receipt["method"] == "fresh_full_review", f"Reused review: {key}")
        review = receipt["review"]
        verify("reused_window_signature" not in review, f"Reused windows: {key}")
        verify(review["visual_reviewed"], f"No visual review: {key}")
        old_path = (prior.parent / ref["current_receipt"]).resolve()
        verify(
            sha(old_path) == ref["current_review_sha256"],
            f"Prior receipt changed: {key}",
        )
        old = read_json(old_path)["review"]
        for field in ("picture_sha256", "timing_signature", "frame_count"):
            verify(
                review[field] == old[field],
                f"Source evidence differs for {key}/{field}",
            )
        frame_count = review["frame_count"]
        covered = [
            n
            for window in review["windows"]
            for n in range(window["start_frame"], window["end_frame"] + 1)
        ]
        verify(covered == list(range(frame_count)), f"Incomplete fresh windows: {key}")
        findings = review["findings"]
        index = decision["finding_index"]
        matched = index is not None
        failed = ref["reference"] in {
            "Missing or wrong action",
            "Physical contradiction",
        }
        previously = ref["present_match"] in {"Retained catch", "New catch"}
        verify(failed or not matched, f"Outside denominator: {key}")
        cited = None
        if matched:
            verify(
                type(index) is int and 0 <= index < len(findings),
                f"Invalid finding: {key}",
            )
            cited = findings[index]
            witness = decision["witness"]
            verify(
                0
                <= cited["start_frame"]
                <= witness
                <= cited["end_frame"]
                < frame_count,
                f"Invalid witness: {key}",
            )
        verify(decision["rationale"].strip(), f"Missing adjudication: {key}")
        if failed:
            if matched:
                change = "retained" if previously else "recovered"
            else:
                change = "regressed" if previously else "still missed"
        else:
            change = "outside failure denominator"
        rows.append(
            dict(
                id=key,
                family=ref["family"],
                split=ref["split"],
                reference=ref["reference"],
                failure=failed,
                change=change,
                prior_match=ref["present_match"],
                frames=frame_count,
                source_video_sha256=receipt["video_sha256"],
                receipt_sha256=terminals[key],
                source_video=os.path.relpath(source, output),
                fresh_receipt=os.path.relpath(receipt_path, output),
                reference_frames=ref["reference_frames"],
                primary_observation=ref["primary_observation"],
                finding_index=index,
                finding_origin=(
                    cited.get("origin") or cited.get("detector") or "visual_window"
                )
                if cited
                else "",
                witness=decision.get("witness"),
                finding_description=cited["description"] if cited else "",
                adjudication=decision["rationale"],
                original_explicit_miss=key in explicit_misses,
                prior_miss_mechanism=mechanisms.get(key, ""),
                fresh_findings=len(findings),
                visual_windows=len(review["windows"]),
                unassessed_windows=sum(
                    w.get("verdict") == "unassessed" for w in review["windows"]
                ),
                family_error=review.get("family_evidence", {}).get("error", ""),
                opacity_proposals=len(
                    review.get("visibility_evidence", {}).get("candidates", [])
                ),
                opacity_findings=len(
                    review.get("visibility_evidence", {}).get("findings", [])
                ),
                cue_rejected=decision.get("cue_rejected", ""),
                family_status=review.get("family_evidence", {}).get("status", ""),
                action_status=review.get("action_evidence", {}).get("status", ""),
            )
        )
    groups = []
    for field in ("family", "split", "reference", "prior_miss_mechanism"):
        for name in dict.fromkeys(row[field] for row in rows):
            if not name or (
                field == "reference" and name in {"Unclear", "Cue supported"}
            ):
                continue
            groups.append(
                aggregate(field, name, [row for row in rows if row[field] == name])
            )
    total = aggregate("all", "All cases", rows)
    verify(
        total["documented_failures"]
        == protocol["scope"]["documented_primary_failures"],
        "Failure denominator changed.",
    )
    verify(
        total["prior_matches"] == protocol["scope"]["prior_caught"],
        "Prior matches changed.",
    )
    supported = [row for row in rows if row["reference"] == "Cue supported"]
    verify(
        all(type(row["cue_rejected"]) is bool for row in supported),
        "Known-supported cues need a rejection assessment.",
    )
    write_csv(output / "paired-scenarios.csv", rows)
    write_csv(output / "family-and-split-scores.csv", [*groups, total])
    metrics = dict(
        **total,
        native_frames=sum(r["frames"] for r in rows),
        fresh_receipts=len(rows),
        fresh_manifest_sha256=manifest_sha,
        visual_windows=sum(r["visual_windows"] for r in rows),
        unassessed_windows=sum(r["unassessed_windows"] for r in rows),
        cases_with_unassessed_windows=sum(bool(r["unassessed_windows"]) for r in rows),
        family_evidence_errors=sum(bool(r["family_error"]) for r in rows),
        opacity_proposals=sum(r["opacity_proposals"] for r in rows),
        opacity_findings=sum(r["opacity_findings"] for r in rows),
        all_family_verdicts=dict(Counter(r["family_status"] for r in rows)),
        witness_origins_for_recoveries=dict(
            Counter(r["finding_origin"] for r in rows if r["change"] == "recovered")
        ),
        unmatched_family_verdicts=dict(
            Counter(
                r["family_status"]
                for r in rows
                if r["change"] in {"regressed", "still missed"}
            )
        ),
        supported_family_verdicts=dict(Counter(r["family_status"] for r in supported)),
        original_explicit_misses=len(explicit_misses),
        original_explicit_misses_remaining=[
            r["id"]
            for r in rows
            if r["original_explicit_miss"]
            and r["change"] in {"regressed", "still missed"}
        ],
        known_supported=len(supported),
        known_supported_cue_rejections=sum(r["cue_rejected"] for r in supported),
        unclear_family_verdicts=dict(
            Counter(r["family_status"] for r in rows if r["reference"] == "Unclear")
        ),
    )
    (output / "totals.json").write_text(json.dumps(metrics, indent=2) + "\n")
    render(output, metrics, groups, rows)
    return metrics


def render(out, metrics, groups, rows):
    content = [
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        "<title>Fresh 144-clip realism review</title><style>body{font:16px/1.5 system-ui;max-width:1100px;margin:auto;padding:24px}h1,h2{line-height:1.2}table{border-collapse:collapse}td,th{padding:6px;text-align:left;border-bottom:1px solid #ccc}summary{padding:8px;cursor:pointer}img{max-width:100%;height:auto}a{color:#07557e}</style>",
        "<h1>Fresh realism review</h1>",
        f"<p><b>{metrics['fresh_matches']} of {metrics['documented_failures']} documented failures caught across {metrics['clips']} original clips.</b> {metrics['recovered']} previously missed findings recovered. {metrics['regressed']} previous detections lost. {metrics['remaining']} still lack a matching diagnosis.</p>",
        '<p><a href="paired-scenarios.csv">Paired case scores</a> · <a href="miss-analysis.html">Original 43 misses and source frames</a> · <a href="evaluation-protocol.json">Frozen criteria</a> · <a href="adjudications.json">Case decisions</a></p>',
        "<p>The benchmark was inspected during development. The primary issues come from the original AI-assisted visual audit. The 64 ambiguous cases remain outside the failure denominator.</p>",
        "<table><thead><tr><th>Family, split or failure pattern</th><th>Failures</th><th>Previous</th><th>Fresh</th><th>Gained</th><th>Lost</th><th>Remaining</th></tr></thead><tbody>",
    ]
    for row in groups:
        content.append(
            "<tr>"
            + "".join(
                f"<td>{escape(str(row[key]))}</td>"
                for key in (
                    "name",
                    "documented_failures",
                    "prior_matches",
                    "fresh_matches",
                    "recovered",
                    "regressed",
                    "remaining",
                )
            )
            + "</tr>"
        )
    content.append("</tbody></table>")
    unresolved = metrics["unclear_family_verdicts"]
    content.append(
        f"<p>The fresh run inspected {metrics['native_frames']:,} native frames across {metrics['visual_windows']:,} windows. "
        f"{metrics['unassessed_windows']} windows remained unassessed. "
        f"On {sum(unresolved.values())} cues the reference could not resolve, the family comparison called "
        f"{unresolved.get('missing', 0)} missing and {unresolved.get('supported', 0)} supported, "
        f"and withheld on {unresolved.get('unverified', 0)}. "
        f"{metrics['known_supported_cue_rejections']} of {metrics['known_supported']} supported cues were falsely rejected.</p>"
    )
    if (out / "changed-decisive-frames.jpg").exists():
        content.append(
            '<p><a href="changed-decisive-frames.jpg">Decisive frames for five outcomes</a> · <a href="changed-frames-provenance.json">Source frame hashes and crop coordinates</a></p>'
        )
    if (out / "counterfactuals/results.json").exists():
        content.append(
            '<p><a href="counterfactuals/results.json">Separate real-film direction controls</a> · <a href="counterfactuals/pairs.jpg">Inspect control frames</a></p>'
        )
    if (out / "specificity/index.html").exists():
        content.append(
            '<p><a href="specificity/index.html">Specificity check on ten originally ambiguous clips</a></p>'
        )
    if (out / "examples-of-overclaim.json").exists():
        content.append(
            '<p><a href="examples-of-overclaim.json">Examples of unsupported claims in fresh reviews</a></p>'
        )
    for change in (
        "recovered",
        "regressed",
        "still missed",
        "retained",
        "outside failure denominator",
    ):
        content.append(f"<h2>{change.capitalize()}</h2>")
        for row in (r for r in rows if r["change"] == change):
            key = escape(row["id"], quote=True)
            content.append(
                f"<details><summary>{key} · {escape(row['family'])}</summary>"
            )
            content.append(
                f'<p><b>Original audit</b> {escape(row["primary_observation"])}</p><img loading="lazy" src="source-frames/{key}.jpg" alt="Source frames for {key}">'
            )
            content.append(
                f"<p><b>Fresh assessment</b> {escape(row['adjudication'])}</p>"
            )
            if row["finding_description"]:
                content.append(
                    f"<p><b>Finding at F{row['witness']}</b> {escape(row['finding_description'])}</p>"
                )
            content.append(
                f'<p><a href="{escape(row["source_video"], quote=True)}">Source video</a> · <a href="{escape(row["fresh_receipt"], quote=True)}">Full fresh receipt</a></p></details>'
            )
    (out / "index.html").write_text("".join(content) + "</html>")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("project", "prior", "fresh", "output"):
        parser.add_argument(f"--{arg}", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(compare(args.project, args.prior, args.fresh, args.output), indent=2)
    )
