"""Generate, independently assess and retain shot candidates in a bounded worker job."""

import json

from .domain import identifier
from .ingredients import HANDOFF_DIRECTION
from .jobs import mark
from .providers.connectors import ProviderError
from .repair_evidence import TECHNICAL, preview_iteration, unresolved_action
from .workers.frame_review import compare_scene_signatures, review_frames
from .workers.media_io import _probe
from .workers.shot_repair import generate_candidate


def _severity_frames(review, severity="critical"):
    by_category = {}
    for finding in review["findings"]:
        if finding["severity"] == "critical" or finding["severity"] == severity:
            by_category.setdefault(finding["category"], set()).update(
                range(finding["start_frame"], finding["end_frame"] + 1)
            )
    return {key: len(frames) for key, frames in by_category.items()}


def _improves(candidate, best):
    if candidate["picture_sha256"] == best["picture_sha256"]:
        return False

    # Count reductions elsewhere cannot compensate for a newly introduced splice.
    def transients(review):
        return {
            (f["category"], i)
            for f in review["findings"]
            if f.get("detector") == "temporal_stability"
            for i in range(f["start_frame"], f["end_frame"] + 1)
        }

    if transients(candidate) - transients(best):
        return False
    for severity in ("major", "critical"):
        counts = _severity_frames(candidate, severity)
        prior = _severity_frames(best, severity)
        if any(count > prior.get(key, 0) for key, count in counts.items()):
            return False
    # An unreadable hand must not earn a win by removing previously visible evidence.
    if candidate["unassessed_frames"] > best["unassessed_frames"]:
        return False
    if unresolved_action(candidate, required_by=best):
        return False
    if (
        unresolved_action(best)
        and candidate["affected_frames"] <= best["affected_frames"]
    ):
        return True
    return (
        candidate["affected_frames"],
        candidate["unassessed_frames"],
        sum(_severity_frames(candidate).values()),
    ) < (
        best["affected_frames"],
        best["unassessed_frames"],
        sum(_severity_frames(best).values()),
    )


def _bind_confirmed_findings(assessment, confirmed):
    """Calibrate on the exact source before allowing a machine to score disappearance."""
    detected = assessment["findings"]
    severity_rank = {"minor": 0, "major": 1, "critical": 2}
    confirmed_frames = set()
    gaps = []
    for report in confirmed:
        if report["end_frame"] >= assessment["frame_count"]:
            raise ValueError(
                "A known defect falls outside the selected take's displayed frames."
            )
        frames = set(range(report["start_frame"], report["end_frame"] + 1))
        reproduced = {
            i
            for finding in detected
            if finding["category"] == report["category"]
            and severity_rank[finding["severity"]] >= severity_rank[report["severity"]]
            for i in range(finding["start_frame"], finding["end_frame"] + 1)
        }
        if not frames <= reproduced:
            gaps.append(report)
        confirmed_frames.update(frames)
    for finding in detected:
        confirmed_frames.update(range(finding["start_frame"], finding["end_frame"] + 1))
    assessment.update(
        machine_affected_frames=assessment["affected_frames"],
        affected_frames=len(confirmed_frames),
        mistake_ratio=len(confirmed_frames) / assessment["frame_count"],
        findings=[*detected, *(dict(issue, origin="editor") for issue in confirmed)],
    )
    return gaps


def _take_direction(params, history):
    direction = (
        params["ingredients"]["prompt"] + "\n" + params["instruction"].strip()
    ).strip()
    if params.get("review_handoff") and HANDOFF_DIRECTION not in direction:
        direction = HANDOFF_DIRECTION + "\n" + direction
    if (
        history
        and (handoff := history[-1].get("handoff_evidence"))
        and handoff["status"] != "supported"
    ):
        direction = handoff["direction"] + "\n" + direction
    if history and not history[-1]["retained"]:
        rejected = history[-1]
        # Learn from a rejected branch without misattributing its frame indices to the retained parent.
        notes = [
            f"Discarded repair {rejected['iteration']} did not improve the retained take.",
            f"Its reviewer left {rejected['unassessed_frames']} of {rejected['frame_count']} frames uncertain.",
        ]
        if rejected.get("scene_comparison", {}).get("requires_review"):
            notes.append(
                "It changed the scene. Preserve the reference people, setting and composition."
            )
        findings = sorted(
            rejected["findings"],
            key=lambda f: {"critical": 0, "major": 1}.get(f["severity"], 2),
        )
        notes.extend(
            "Avoid the previous attempt's fault: " + f["description"]
            for f in findings[:4]
        )
        direction = direction[:12500] + "\n" + "\n".join(notes)
    return direction[:16000]


def run_repair_loop(db, pid, rid, owner, doc, paths, out):
    def owned(c):
        row = db.lookup(c, pid, rid, lock=True)
        if row["state"] != "running" or row["data"].get("owner") != owner:
            raise RuntimeError("The repair job was cancelled or reclaimed.")
        return row

    with db.transaction() as c:
        data = owned(c)["data"]
    params = data["params"]
    shot = next(s for s in doc["shots"] if s["id"] == params["shot_id"])
    source_id = params.get("source_asset_id")
    source = next((a for a in doc["assets"] if a["id"] == source_id), None)
    ingredients = params["ingredients"]
    refs = ingredients["references"]
    corrected_opening = params.get("corrected_opening_id")
    instruction = "\n".join(
        filter(
            None,
            [
                shot["description"][:5000],
                params["instruction"].strip(),
                *(
                    "Check whether the visible action supports or contradicts this prior observation: "
                    + note
                    for note in dict.fromkeys(
                        [
                            *params["editorial_notes"],
                            *(
                                f["description"]
                                for f in params.get("confirmed_findings", [])
                            ),
                        ]
                    )
                ),
            ],
        )
    )
    needs_editor = bool(params["editorial_notes"]) or any(
        f["severity"] == "critical" and f["category"] not in TECHNICAL
        for f in params.get("confirmed_findings", [])
    )
    state = data.get("loop", {"next_iteration": 0, "pending": None})
    result = data.get("result") or dict(
        history=[],
        interrupted_iterations=[],
        best_iteration=None,
        baseline_ratio=None,
        best_ratio=None,
        relative_reduction=None,
        stop_reason=None,
        verification_gaps=[],
        editorial_notes=params["editorial_notes"],
        editorial_status="changes_required"
        if params["editorial_notes"] or params.get("confirmed_findings")
        else "awaiting_review",
    )
    outputs = data.get("outputs", {})
    history = result["history"]
    best = next(
        (h for h in history if h["iteration"] == result["best_iteration"]), None
    )

    def check_active():
        with db.engine.connect() as c:
            row = db.lookup(c, pid, rid)
            if row["state"] != "running" or row["data"].get("owner") != owner:
                raise RuntimeError("The repair job was cancelled or reclaimed.")

    def checkpoint():
        with db.transaction() as c:
            row = owned(c)
            mark(
                c,
                row,
                "running",
                dict(row["data"], loop=state, result=result, outputs=outputs),
            )

    # Reserve each attempt before invoking a generator. After a crash, review a
    # saved candidate or charge an interrupted generation to the original budget.
    pending = state["pending"]
    if pending and "video" not in pending:
        if pending["iteration"] == 0 and not source:
            raise RuntimeError(
                "Baseline generation was interrupted before a take was saved."
            )
        if pending["iteration"] > 0:
            result["interrupted_iterations"].append(pending["iteration"])
        else:
            state["next_iteration"] = (
                0  # Reopening an existing source costs no generation.
            )
        state["pending"] = None
        checkpoint()

    while not result["stop_reason"]:
        pending = state["pending"]
        if pending is None:
            i = state["next_iteration"]
            if i > params["max_iterations"]:
                result["stop_reason"] = "iteration_limit"
                break
            pending = dict(
                iteration=i,
                parent_iteration=best["iteration"] if best else None,
                seed=(params["seed"] + i) % 2**31,
            )
            state.update(pending=pending, next_iteration=i + 1)
            checkpoint()
            if i == 0 and source:
                file = paths[source_id]
                if float(_probe(file)["format"]["duration"]) > 15.001:
                    raise ValueError("Choose a single take up to 15 seconds.")
                video = dict(name=source["name"], sha256=source["sha256"])
                generation = {"operation": "existing_take", "uses_model": False}
            else:
                file = out / f"repair-{rid[:8]}-{i:02}.mp4"
                generation = generate_candidate(
                    file,
                    prompt=_take_direction(params, history),
                    aspect=params["aspect"],
                    language=params["language"],
                    duration=shot["duration"] if not best else best["duration_seconds"],
                    seed=pending["seed"],
                    reference=paths[refs[0]] if refs else None,
                    parent=db.resolve(best["sha256"]) if best else None,
                    corrected_opening=paths[corrected_opening]
                    if corrected_opening and best and best["iteration"] == 0
                    else None,
                    findings=best["findings"] + best.get("review_hints", [])
                    if best
                    else None,
                )
                video = dict(name=file.name, sha256=db.blob(file))
            pending.update(video=video, generation=generation)
            outputs[f"take_{i}"] = video
            checkpoint()
        i = pending["iteration"]
        video = pending["video"]
        try:
            assessment = review_frames(
                db.resolve(video["sha256"]),
                instruction=instruction,
                mode=params["mode"],
                region=params.get("region"),
                check_active=check_active,
                review_handoff=params.get("review_handoff", False),
            )
        except ProviderError:
            if params["mode"] != "visual" or pending.get("review_retries"):
                raise
            pending["review_retries"] = 1
            checkpoint()
            continue
        if params.get("review_handoff") and not assessment.get("handoff_evidence"):
            raise ValueError("Required handoff evidence is missing.")
        if best and any(
            assessment[k] != best[k]
            for k in (
                "review_signature",
                "timing_signature",
                "frame_count",
                "width",
                "height",
            )
        ):
            raise ValueError(
                "Candidate timing, geometry or review configuration changed; scores cannot be compared."
            )
        # A previously reviewed picture keeps its measured score even if rerun with a noisy critic.
        duplicate = next(
            (h for h in history if h["picture_sha256"] == assessment["picture_sha256"]),
            None,
        )
        if duplicate:
            assessment = {key: duplicate[key] for key in assessment}
        if i == 0 and params.get("confirmed_findings"):
            result["verification_gaps"] = _bind_confirmed_findings(
                assessment, params["confirmed_findings"]
            )
        scene = (
            compare_scene_signatures(
                history[0]["scene_signature"], assessment["scene_signature"]
            )
            if history
            else None
        )
        retain = best is None or (
            not result["verification_gaps"]
            and not scene["requires_review"]
            and _improves(assessment, best)
        )
        entry = dict(
            assessment,
            sha256=video["sha256"],
            iteration=i,
            retained=retain,
            scene_comparison=scene,
            review_retries=pending.get("review_retries", 0),
            parent_iteration=pending["parent_iteration"],
            seed=pending["seed"],
            generation=pending["generation"],
        )
        history.append(entry)
        if retain:
            best = entry
            outputs.setdefault("best_video", video)
        baseline = history[0]["affected_frames"]
        reduction = (
            (baseline - best["affected_frames"]) / baseline if baseline else None
        )
        result.update(
            best_iteration=best["iteration"],
            best_ratio=best["mistake_ratio"],
            baseline_ratio=history[0]["mistake_ratio"],
            relative_reduction=reduction,
        )
        actionable = best["findings"] or best.get("review_hints")
        if i == 0 and corrected_opening and not actionable:
            # The editor supplied a replacement even when the critic missed the original fault.
            actionable = True
        if i == 0 and not baseline and not actionable:
            uncertain = (
                best["unassessed_frames"] or needs_editor or unresolved_action(best)
            )
            result["stop_reason"] = (
                "review_inconclusive" if uncertain else "baseline_clear"
            )
        elif (
            best["iteration"] > 0
            and (
                reduction is not None
                and reduction >= params["target_reduction"]
                or baseline == 0
                and unresolved_action(history[0])
            )
            and not unresolved_action(best, required_by=history[0])
            and not best["unassessed_frames"]
            and not result["verification_gaps"]
            and not _severity_frames(best)
        ):
            if needs_editor:
                result["stop_reason"] = "review_inconclusive"
            elif baseline:
                result["stop_reason"] = "target_reached"
            else:
                result["stop_reason"] = (
                    "handoff_supported"
                    if params.get("review_handoff")
                    else "action_supported"
                )
        elif not actionable:
            result["stop_reason"] = "review_inconclusive"
        state["pending"] = None
        checkpoint()

    # Keep exploratory parents accessible by iteration. Publish a replacement only
    # when its completed review justifies showing it in place of the starting take.
    index = preview_iteration(result)
    published = next(h for h in history if h["iteration"] == index)
    best_file = outputs[f"take_{index}"]
    outputs["best_video"] = best_file
    existing = source_id if index == 0 else None
    aid = existing or identifier()
    result.update(asset_id=aid, output_iteration=index)
    if result["stop_reason"] in {"review_inconclusive", "iteration_limit"}:
        result["editorial_status"] = "changes_required"
    result["mode"] = params["mode"]
    report = out / "repair-report.json"
    report.write_text(
        json.dumps(
            dict(
                project_id=pid,
                shot_id=shot["id"],
                job_id=rid,
                project_version=doc["version"],
                parameters=params,
                **result,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
    outputs["report"] = dict(name=report.name, sha256=db.blob(report))
    with db.transaction() as c:
        row = owned(c)
        if not existing:
            current = db.project(pid, c, lock=True)
            models = [
                h["generation"]
                for h in history
                if h["iteration"] <= index
                and h["retained"]
                and h["generation"].get("uses_model", True)
            ]
            current["assets"].append(
                dict(
                    id=aid,
                    name=best_file["name"],
                    sha256=best_file["sha256"],
                    kind="video",
                    media_type="video/mp4",
                    rights="Unreviewed",
                    expiry=None,
                    duration_seconds=published["duration_seconds"],
                    url=f"/api/projects/{pid}/assets/{aid}",
                    source="local-generation" if models else "shot-repair",
                    provenance=dict(
                        job=rid,
                        shot=shot["id"],
                        version=doc["version"],
                        inputs=list(
                            dict.fromkeys(
                                ([source_id] if source_id else [])
                                + (
                                    [corrected_opening]
                                    if corrected_opening and index
                                    else []
                                )
                                + refs
                            )
                        ),
                        generation=models[-1] if models else published["generation"],
                        generation_chain=models,
                        review_iteration=index,
                        review_report_sha256=outputs["report"]["sha256"],
                    ),
                )
            )
            db.save(c, current, "Added a reviewed repair candidate", current["version"])
        mark(
            c,
            row,
            "completed",
            dict(row["data"], loop=state, result=result, outputs=outputs),
        )
