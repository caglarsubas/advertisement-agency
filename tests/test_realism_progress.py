import hashlib
import json

import pytest

from scripts.realism_progress import progress


def test_progress_counts_generated_reviewed_failed_and_unfinished(tmp_path):
    cases = [
        dict(id=name, split=split, family=family)
        for name, split, family in (
            ("ready", "development", "Motion"),
            ("partial", "development", "Motion"),
            ("skipped", "development", "Motion"),
            ("unfinished", "holdout", "Rigidity"),
            ("review-failed", "holdout", "Rigidity"),
        )
    ]
    manifest = json.dumps({"scenarios": cases}).encode()
    (tmp_path / "manifest.json").write_bytes(manifest)
    digest = hashlib.sha256(manifest).hexdigest()

    def receipt(key, filename, **values):
        path = tmp_path / "cases" / key / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(case_id=key, manifest_sha256=digest, **values)))
        return path

    for key in ("ready", "partial", "review-failed"):
        p = receipt(key, "generation/metadata.json", sha256="take")
        (p.parent / "take.mp4").write_bytes(b"generated video")
    reviewed = receipt("ready", "review.json", video_sha256="take")
    receipt("skipped", "failure.json")
    receipt("review-failed", "failure.json")
    # A stage artifact alone must not count as a published generation.
    receipt("unfinished", "tmp-generation/metadata.json")
    table = progress(tmp_path)
    assert "| Motion | 3 | 2 | 1 | 1 | 1 |" in table
    assert "| Rigidity | 2 | 1 | 0 | 1 | 1 |" in table
    assert "| **Total** | 3 | 2 | 1 | 1 | 1 |" in table
    reviewed.write_text(json.dumps({"case_id": "ready", "manifest_sha256": "other"}))
    with pytest.raises(ValueError, match="Receipt does not match"):
        progress(tmp_path)


def test_progress_requires_manifest_and_rejects_invalid_ids(tmp_path):
    with pytest.raises(FileNotFoundError):
        progress(tmp_path)
    case = {"id": "../outside", "family": "Motion", "split": "holdout"}
    (tmp_path / "manifest.json").write_text(json.dumps({"scenarios": [case]}))
    with pytest.raises(ValueError, match="Unsafe or duplicate"):
        progress(tmp_path)
