"""Attach hand/cup trajectories and localized transfer evidence to a shot review."""

import hashlib
import json
import os
import re


def is_cup_brief(instruction: str) -> bool:
    """Object scope for the cup detector; callers separately establish a handoff."""
    return bool(re.search(r"\b(?:cups?|mugs?|tumblers?|teacups?)\b", instruction, re.I))


def tracking_enabled():
    """Enable native detector inference on workers provisioned for cup tracking."""
    setting = os.getenv("STUDIO_TRACK_CUP_HANDOFF", "").strip().lower()
    if setting:
        if setting not in {"1", "true", "yes", "0", "false", "no"}:
            raise ValueError("Set STUDIO_TRACK_CUP_HANDOFF to 1 or 0.")
        return setting in {"1", "true", "yes"}
    from .handoff_tracking import MODELS, model_directory

    return all((model_directory() / name).is_file() for name in MODELS)


def review_tracked_handoff(path, *, check_active=None):
    from .handoff_events import assess_transfer
    from .handoff_tracking import track_handoff_video

    tracks = track_handoff_video(path, check_active=check_active)
    composition = None
    paired = any(
        len({h["person_id"] for h in row["hands"] if h.get("person_id") is not None})
        >= 2
        for row in tracks["frames"]
    )
    if not paired:
        from .handoff_visibility import sample_composition

        if check_active:
            check_active()
        composition = sample_composition(path, tracks["frame_count"])
    evidence = assess_transfer(tracks, composition=composition)
    # Keep the detector outputs beside the verdict so every cited frame is inspectable.
    return {**evidence, "tracks": tracks, "composition": composition}


def merge_tracked_handoff(assessment, evidence):
    """Preserve the general review; add the transfer verdict and its source evidence."""
    count = assessment["frame_count"]
    if evidence["tracks"]["frame_count"] != count:
        raise ValueError(
            "The handoff tracks and shot review cover different frame counts."
        )
    status = evidence["status"]
    if status not in {"supported", "contradicted", "unverified"}:
        raise ValueError("Invalid tracked handoff status.")
    additions = []
    for finding in evidence["findings"]:
        start, end = finding["start_frame"], finding["end_frame"]
        if not 0 <= start <= end < count:
            raise ValueError("The handoff finding is outside the reviewed shot.")
        witnesses = sorted(set(finding["evidence_frames"]))
        if not witnesses or not all(start <= n <= end for n in witnesses):
            raise ValueError("The handoff finding lacks valid source frame witnesses.")
        # The event spans a time interval. Only directly cited frames enter the defect count.
        additions.extend(
            {**finding, "start_frame": n, "end_frame": n, "origin": "tracked_handoff"}
            for n in witnesses
        )
    if status == "contradicted" and not additions:
        raise ValueError("A contradicted handoff requires a localized finding.")
    findings = [*assessment["findings"], *additions]
    affected = {
        n for f in findings for n in range(f["start_frame"], f["end_frame"] + 1)
    }
    hints = list(assessment.get("review_hints", []))
    if status != "supported":
        hints.append(
            dict(
                category="action",
                severity="major",
                start_frame=0,
                end_frame=count - 1,
                origin="tracked_handoff",
                description=evidence["direction"],
            )
        )
    signature = hashlib.sha256(
        json.dumps(
            [
                assessment["review_signature"],
                evidence["revision"],
                evidence["tracks"]["configuration"],
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    updated = dict(
        assessment,
        handoff_evidence=evidence,
        review_signature=signature,
        findings=findings,
        review_hints=hints,
        affected_frames=len(affected),
        mistake_ratio=len(affected) / count,
    )
    if prior := assessment.get("handoff_evidence"):
        updated["prior_handoff_evidence"] = prior
    return updated
