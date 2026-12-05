import csv
import json
import sqlite3

import pytest

from scripts import score_fresh_family_review as score


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return score.sha(path)


def corpus(tmp_path):
    fresh = tmp_path / "fresh"
    report = tmp_path / "report"
    report.mkdir()
    case = "rotation"
    source = tmp_path / "take.mp4"
    source.write_bytes(b"same input")
    manifest_hash = save(fresh / "manifest.json", {"scenarios": [{"id": case}]})
    review = dict(
        frame_count=2,
        timing_signature="fixed timeline",
        picture_sha256="fixed raster",
        visual_reviewed=True,
        windows=[dict(start_frame=0, end_frame=1)],
        findings=[],
    )
    old_hash = save(tmp_path / "earlier.json", {"review": review})
    prior = tmp_path / "previous.csv"
    ref = dict(
        id=case,
        family="Rigidity and scale",
        split="development",
        reference="Missing or wrong action",
        present_match="Retained catch",
        source_mp4=source.name,
        source_video_sha256=score.sha(source),
        current_receipt="earlier.json",
        current_review_sha256=old_hash,
        reference_frames="F0, F1",
        primary_observation="The block remains face-on.",
    )
    with prior.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ref.keys())
        writer.writeheader()
        writer.writerow(ref)
    final_hash = save(
        fresh / "cases" / case / "review.json",
        dict(
            case_id=case,
            manifest_sha256=manifest_hash,
            method="fresh_full_review",
            video_sha256=score.sha(source),
            review=review,
        ),
    )
    with sqlite3.connect(fresh / "run.sqlite3") as db:
        db.execute("create table control(status, manifest_sha256)")
        db.execute("insert into control values ('complete', ?)", (manifest_hash,))
        db.execute("create table terminal(case_id, outcome, receipt_sha256)")
        db.execute("insert into terminal values (?, 'reviewed', ?)", (case, final_hash))
    save(
        report / "evaluation-protocol.json",
        dict(
            source_hashes={prior.name: score.sha(prior)},
            scope=dict(total=1, documented_primary_failures=1, prior_caught=1),
        ),
    )
    save(
        report / "adjudications.json",
        {
            case: dict(
                receipt_sha256=final_hash,
                finding_index=None,
                rationale="The fresh review produced no matching localized finding.",
            )
        },
    )
    return tmp_path, prior, fresh, report


def test_fresh_case_can_lose_prior_detection(tmp_path):
    result = score.compare(*corpus(tmp_path))
    assert result["regressed"] == result["remaining"] == 1
    assert result["fresh_matches"] == 0


def test_reject_decision_for_another_receipt(tmp_path):
    project, prior, fresh, report = corpus(tmp_path)
    decisions = score.read_json(report / "adjudications.json")
    decisions["rotation"]["receipt_sha256"] = "replaced"
    save(report / "adjudications.json", decisions)
    with pytest.raises(ValueError, match="Stale adjudication"):
        score.compare(project, prior, fresh, report)


def test_recovery_must_point_to_real_finding(tmp_path):
    project, prior, fresh, report = corpus(tmp_path)
    decisions = score.read_json(report / "adjudications.json")
    decisions["rotation"].update(finding_index=0, witness=1)
    save(report / "adjudications.json", decisions)
    with pytest.raises(ValueError, match="Invalid finding"):
        score.compare(project, prior, fresh, report)
