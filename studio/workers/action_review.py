"""Whole-shot visual evidence for a requested action, independent of local defect windows."""

from __future__ import annotations

import base64
import json
import re
from io import BytesIO
from typing import Literal

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, ImageStat
from pydantic import BaseModel, ConfigDict, Field

from ..providers import connectors


REVISION = "shot-action-evidence-v1"


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    frame: int
    visibility: Literal["shown", "contradicted", "unreadable"]
    observation: str = Field(min_length=4, max_length=350)


class Transition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    classification: Literal["ordinary_motion", "unresolved", "physical_violation"]
    category: Literal[
        "object_continuity", "anatomy", "contact", "motion", "scene_continuity"
    ]
    earlier_frame: int
    later_frame: int
    description: str = Field(min_length=4, max_length=400)


class ActionReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action_type: Literal["changing", "stable"]
    before: Observation
    event: Observation
    after: Observation
    transitions: list[Transition] = Field(max_length=3)


def _indices(frames):
    """Cover the timeline, with adjacent frames around two separated visible changes."""
    count = len(frames)
    if count <= 18:
        return list(range(count))
    regular = {round(i * (count - 1) / 10) for i in range(11)}
    deltas = []
    previous = None
    for i, path in enumerate(frames):
        with Image.open(path) as image:
            small = image.convert("RGB").resize((32, 18), Image.Resampling.BOX)
        if previous is not None:
            energy = sum(ImageStat.Stat(ImageChops.difference(small, previous)).mean)
            deltas.append((energy, i))
        previous = small
    first = max(deltas)[1]
    second = max((pair for pair in deltas if abs(pair[1] - first) > count // 8))[1]
    return sorted(
        regular
        | {max(0, min(count - 1, i + d)) for i in (first, second) for d in (-1, 0, 1)}
    )


def _sheet(frames, indices):
    width, height, cols = 288, 162, 4
    sheet = Image.new(
        "RGB",
        (width * cols, ((len(indices) + cols - 1) // cols) * (height + 21)),
        "#151515",
    )
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=17)
    for pos, i in enumerate(indices):
        x, y = (pos % cols) * width, (pos // cols) * (height + 21)
        with Image.open(frames[i]) as frame:
            panel = ImageOps.contain(frame, (width, height), Image.Resampling.LANCZOS)
            sheet.paste(
                panel,
                (x + (width - panel.width) // 2, y + (height - panel.height) // 2),
            )
        draw.text((x + 5, y + height), f"F{i}", fill="white", font=font)
    stream = BytesIO()
    sheet.save(stream, "JPEG", quality=92)
    return base64.b64encode(stream.getvalue()).decode("ascii")


def _findings(report, observations, indices, repeated):
    findings = []
    for item in report.transitions:
        if item.classification != "physical_violation":
            continue
        lo, hi = item.earlier_frame, item.later_frame
        if lo not in indices or hi not in indices or not lo < hi:
            raise ValueError("A transition cited frames outside the supplied panels.")
        if all(n in repeated for n in range(lo + 1, hi + 1)):
            continue
        findings.append(
            dict(
                category=item.category,
                severity="major",
                description=item.description,
                evidence_frames=[lo, hi],
            )
        )
    contradictions = [o for o in observations if o["visibility"] == "contradicted"]
    if contradictions:
        findings.insert(
            0,
            dict(
                category="action",
                severity="critical",
                description="Required shot evidence contradicted. "
                + " ".join(
                    f"F{o['frame']}: {o['observation']}" for o in contradictions
                ),
                evidence_frames=sorted({o["frame"] for o in contradictions}),
            ),
        )
    return findings


# Only reconcile an explicit denial of the *requested* evidence. "The hand is
# not touching the released cup" or "no visible change in static support" can be positive.
_DENIED_CUE = re.compile(
    r"\b(?:requested|required|intended|specified|expected)\s+[^.;!?]{0,64}?\s+"
    r"(?:(?:is|are|was|were)\s+(?:(?:not|never)\s+(?:visible|shown|seen|present|demonstrated|observed|performed)|"
    r"absent|missing|obscured|unreadable|unclear)|(?:does|did)\s+not\s+(?:happen|occur|appear)|"
    r"never\s+(?:happens|occurs|appears))\b",
    re.IGNORECASE,
)


def _schema(indices):
    schema = ActionReport.model_json_schema()
    schema["$defs"]["Observation"]["properties"]["frame"]["enum"] = indices
    for field in ("earlier_frame", "later_frame"):
        schema["$defs"]["Transition"]["properties"][field]["enum"] = indices
    # Ordered anchors prevent invented or reversed references. Allow neighbors at
    # the endpoints for visibility, with the remainder available to locate the event.
    pad = 2 if len(indices) >= 8 else 1
    phases = (indices[:pad], indices[pad:-pad] or indices, indices[-pad:])
    for phase, allowed in zip(("before", "event", "after"), phases):
        schema["properties"][phase] = dict(schema["$defs"]["Observation"])
        schema["properties"][phase]["properties"] = dict(
            schema["$defs"]["Observation"]["properties"],
            frame={"type": "integer", "enum": allowed},
        )
    return schema


def assess_action(frames, instruction, windows, model, repeated):
    indices = _indices(frames)
    # The saved narrow-window notes can point to an event. Never treat them as pixel evidence.
    sample = sorted(
        {
            round(i * (len(windows) - 1) / min(15, max(1, len(windows) - 1)))
            for i in range(min(len(windows), 16))
        }
    )
    notes = [
        {
            "range": [windows[i]["start_frame"], windows[i]["end_frame"]],
            "note": windows[i]["observation"][:340],
        }
        for i in sample
    ]
    prompt = (
        "Independently audit the entire video using the chronological, labelled image panels. "
        "First identify the actually visible actor(s), objects and environment. The brief is a requirement, "
        "never evidence. Compare the same subject relative to a fixed landmark across time. Ignore camera "
        "or texture shimmer when judging whether an object moved. Describe the ACTUAL contents of each cited "
        "frame in short, concrete words; never narrate the intended scene from its prompt. "
        "Judge its required before state, main event, and final state. For a static test inspect the same "
        "required relationship at three distinct times. For an action describe what actually changed, including "
        "who touched, released, moved or supported what. Shared motion cannot establish support. "
        "For each phase choose shown only with affirmative visible evidence, contradicted when a readable scene "
        "shows the wrong subject, a different action, an unchanged position despite requested motion, "
        "or a missing required actor or result. If detail is obscured, unidentifiable, ambiguous or off-camera "
        "choose unreadable. If a local note points out a missing action, verify it against these panels. "
        "A phase that you describe as absent or wrong must be contradicted when visible, unreadable otherwise. "
        "Read the labelled frames in order and cite distinct before, event and after frame numbers when "
        "there are three or more frames. For transitions, separately inspect physical continuity of visible "
        "silhouettes, opacity, rigid edges and identity, especially around closer-spaced panels. "
        "Only record demonstrable physical violations with a pair of labelled frames. Natural occlusion and "
        "ordinary object entry/exit are not violations. A steady object, camera pan or expected motion "
        "is ordinary_motion. Use physical_violation only when an identified body or prop visibly "
        "violates a specific constraint across the cited pictures. Skip uneventful transitions. "
        "Use short factual descriptions.\n"
        f"Only these frame labels are available: {indices}.\n"
        f"Brief and required visible evidence:\n{instruction}\n"
        f"Other reviewer's fallible local notes, for verification only:\n{json.dumps(notes, ensure_ascii=False)}"
    )
    raw = connectors._request(
        connectors.ROUTES["ollama"],
        "",
        "/api/chat",
        {
            "model": model,
            "stream": False,
            "format": _schema(indices),
            "messages": [
                {"role": "user", "content": prompt, "images": [_sheet(frames, indices)]}
            ],
            "options": {"temperature": 0, "seed": 42, "num_predict": 950},
        },
    )
    base = {
        "revision": REVISION,
        "sampled_frames": indices,
        "findings": [],
        "observations": [],
    }
    try:
        if raw.get("done_reason") == "length":
            raise ValueError("Truncated whole-shot assessment.")
        report = ActionReport.model_validate_json(raw["message"]["content"])
        observations = [
            dict(phase=k, **getattr(report, k).model_dump())
            for k in ("before", "event", "after")
        ]
        cited = [o["frame"] for o in observations]
        if (
            any(i not in indices for i in cited)
            or cited != sorted(cited)
            or len(set(cited)) < min(3, len(frames))
        ):
            raise ValueError(
                "Whole-shot observations did not cite ordered, distinct displayed frames."
            )
        for observation in observations:
            if observation["visibility"] == "shown" and _DENIED_CUE.search(
                observation["observation"]
            ):
                observation["visibility"] = "unreadable"
                observation["conflicting_claim"] = True
        fs = _findings(report, observations, indices, repeated)
    except (KeyError, TypeError, ValueError):
        return dict(
            base,
            status="unverified",
            error="Invalid or incomplete whole-shot frame evidence.",
        )
    if any(o["visibility"] == "contradicted" for o in observations):
        status = "missing"
    elif all(o["visibility"] == "shown" for o in observations):
        # Identical images cannot demonstrate change. A still life can legitimately be supported.
        frozen = report.action_type == "changing" and all(
            i in repeated for i in range(cited[0] + 1, cited[-1] + 1)
        )
        status = (
            "unverified"
            if frozen or (report.action_type == "changing" and len(frames) < 3)
            else "supported"
        )
    else:
        status = "unverified"
    return dict(
        base,
        status=status,
        action_type=report.action_type,
        observations=observations,
        findings=fs,
    )


def merge_action(assessment, evidence):
    """Count localized evidence once. A shot-level omission does not prove 80 bad frames."""
    findings = list(assessment["findings"])
    hints = list(assessment["review_hints"])
    uncertain = {
        i for lo, hi in assessment["unassessed_ranges"] for i in range(lo, hi + 1)
    }
    for finding in evidence["findings"]:
        indices = finding["evidence_frames"]
        # Keep the comparison as evidence, but only localize a transition at the latter frame.
        affected = indices if finding["category"] == "action" else indices[-1:]
        for n in affected:
            findings.append(
                dict(finding, start_frame=n, end_frame=n, origin="shot_action_review")
            )
    if evidence["status"] == "missing":
        hints.append(
            dict(
                category="action",
                severity="critical",
                origin="shot_action_review",
                start_frame=0,
                end_frame=assessment["frame_count"] - 1,
                description="Retake the full action with its visible beginning, event and result. "
                + next(
                    f["description"]
                    for f in evidence["findings"]
                    if f["category"] == "action"
                ),
            )
        )
    if evidence["status"] == "unverified":
        unreadable = [
            o for o in evidence["observations"] if o["visibility"] == "unreadable"
        ]
        unclear = [o["frame"] for o in unreadable] or evidence["sampled_frames"]
        uncertain.update(unclear)
        reason = " ".join(f"F{o['frame']}: {o['observation']}" for o in unreadable)
        hints.append(
            dict(
                category="action",
                severity="major",
                origin="shot_action_review",
                start_frame=min(unclear),
                end_frame=max(unclear),
                description="The required shot action needs clearer evidence. "
                + (
                    reason
                    or evidence.get(
                        "error",
                        "The cited images do not establish the required change.",
                    )
                ),
            )
        )
    affected = {
        i for f in findings for i in range(f["start_frame"], f["end_frame"] + 1)
    }
    from .frame_review import _runs

    return dict(
        assessment,
        action_evidence=evidence,
        findings=findings,
        review_hints=hints,
        affected_frames=len(affected),
        mistake_ratio=len(affected) / assessment["frame_count"],
        unassessed_ranges=_runs(uncertain),
        unassessed_frames=len(uncertain),
    )
