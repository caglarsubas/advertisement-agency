"""Bind editorial feedback to the actual video and carry it through related repairs."""

from collections import defaultdict

from sqlalchemy import select

from .storage import records


TECHNICAL = {"luminance_flash", "freeze", "temporal_jump", "contrast_rebound"}


def defects_for_shot(c, pid, sid=None):
    rows = c.execute(
        select(records.c.data)
        .where(records.c.project_id == pid, records.c.kind == "continuity_defect")
        .order_by(records.c.timestamp.desc(), records.c.id)
    ).scalars()
    return [row for row in rows if sid is None or row["input"]["shot_id"] == sid]


def source_feedback(c, doc, shot, source, mode, confirmed):
    # An upload may be byte-identical to an intermediate repair that never entered
    # the library. Follow actual input/output hashes, restricted to this shot.
    videos = {a["id"]: a for a in doc["assets"] if a["media_type"].startswith("video/")}
    parents = defaultdict(set)
    for asset in videos.values():
        prov = asset.get("provenance") or {}
        if prov.get("shot") in (None, shot):
            parents[asset["sha256"]].update(
                videos[aid]["sha256"] for aid in prov.get("inputs", []) if aid in videos
            )
    previous = defaultdict(list)
    runs = c.execute(
        select(records.c.data)
        .where(records.c.project_id == doc["id"], records.c.kind == "repair-loop")
        .order_by(records.c.timestamp, records.c.id)
    ).scalars()
    for run in runs:
        params = run["params"]
        if params["shot_id"] != shot:
            continue
        outputs = run.get("outputs", {})
        baseline = (
            outputs.get("take_0") or videos.get(params.get("source_asset_id")) or {}
        ).get("sha256")
        if not baseline:
            continue
        previous[baseline].extend(params.get("confirmed_findings", []))
        for entry in (run.get("result") or {}).get("history", []):
            parent = outputs.get(f"take_{entry.get('parent_iteration')}")
            if parent:
                parents[entry["sha256"]].add(parent["sha256"])
    start = source["sha256"]
    lineage = set()
    pending = [start]
    while pending:
        sha = pending.pop()
        if sha not in lineage:
            lineage.add(sha)
            pending.extend(parents[sha] - lineage)
    notes = []
    for row in defects_for_shot(c, doc["id"], shot):
        context = row["context"]
        sha = context.get("sha256") or videos.get(context["asset_id"], {}).get("sha256")
        if sha in lineage:
            notes.append(row["input"]["description"])
    findings = list(confirmed)
    for sha in sorted(lineage):
        for issue in previous[sha]:
            if sha == start and (mode == "visual" or issue["category"] in TECHNICAL):
                if issue not in findings:
                    findings.append(issue)
            else:
                # Frame numbers from a different performance are not observations of this take.
                notes.append(issue["description"])
    return list(dict.fromkeys(notes)), findings


def unresolved_action(review, *, required_by=None):
    """Check every action assessment that this take or its comparison requires."""
    return any(
        (review.get(key) or {}).get("status") != "supported"
        for key in ("action_evidence", "handoff_evidence", "family_evidence")
        if key in review or key in (required_by or {})
    )


def preview_iteration(result):
    """An archived score can be examined even when its candidate failed delivery."""
    index = result.get("best_iteration")
    if not index or result.get("stop_reason") not in {
        "target_reached",
        "handoff_supported",
        "action_supported",
    }:
        return 0
    entry = next((h for h in result["history"] if h["iteration"] == index), None)
    if (
        not entry
        or result.get("editorial_notes")
        or result.get("verification_gaps")
        or unresolved_action(entry, required_by=result["history"][0])
        or entry["unassessed_frames"]
        or any(f["severity"] == "critical" for f in entry["findings"])
    ):
        return 0
    return index


def repair_view(job, row, defects):
    if job["kind"] != "repair-loop" or not job["result"]:
        return job
    result = job["result"]
    index = preview_iteration(result)
    outputs = row["data"].get("outputs", {})
    measured = outputs.get(f"take_{result.get('best_iteration')}") or {}
    asset_id = result.get("asset_id")
    notes = [
        d["input"]["description"]
        for d in defects
        if d["input"]["shot_id"] == job["shot_id"]
        and (
            (
                d["context"].get("sha256")
                and d["context"]["sha256"] == measured.get("sha256")
            )
            or (
                asset_id
                and d["context"].get("asset_id") == asset_id
                and outputs.get("best_video") == measured
            )
        )
    ]
    job["result"] = dict(
        result, output_iteration=0 if notes else index, output_feedback=notes
    )
    if notes or result.get("stop_reason") in {"review_inconclusive", "iteration_limit"}:
        job["result"]["editorial_status"] = "changes_required"
    if "take_0" in job["files"]:
        job["files"]["best_video"] = job["files"][
            f"take_{job['result']['output_iteration']}"
        ]
    return job
