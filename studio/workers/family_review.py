"""Compare a shot's visible contents with its requested physical demonstration."""

from __future__ import annotations

import base64
import math
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic import BaseModel, ConfigDict, Field

from ..providers import connectors


REVISION = "visible-action-comparison-v1"
MAX_OVERVIEW_FRAMES = 80


class StrictReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Inventory(StrictReport):
    beginning: str = Field(min_length=5, max_length=280)
    middle: str = Field(min_length=5, max_length=280)
    ending: str = Field(min_length=5, max_length=280)
    change_relative_to_scene: str = Field(min_length=5, max_length=320)


class Witness(StrictReport):
    frame: int
    visible: str = Field(min_length=5, max_length=260)


class Comparison(StrictReport):
    beginning: Witness
    middle: Witness
    ending: Witness
    difference_or_agreement: str = Field(min_length=8, max_length=450)


def _spread(count, limit):
    size = min(count, limit)
    if size < 2:
        return list(range(size))
    return [round(i * (count - 1) / (size - 1)) for i in range(size)]


def _sheet(frames, indices, cell, cols):
    w, h = cell
    label = 18
    sheet = Image.new(
        "RGB", (w * cols, (h + label) * math.ceil(len(indices) / cols)), "#181818"
    )
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=15)
    for pos, n in enumerate(indices):
        x, y = pos % cols * w, pos // cols * (h + label)
        with Image.open(frames[n]) as source:
            panel = ImageOps.contain(
                source.convert("RGB"), cell, Image.Resampling.LANCZOS
            )
        sheet.paste(panel, (x + (w - panel.width) // 2, y + (h - panel.height) // 2))
        draw.text((x + 4, y + h), f"F{n}", fill="#ffffff", font=font)
    data = BytesIO()
    sheet.save(data, "JPEG", quality=89)
    return base64.b64encode(data.getvalue()).decode("ascii")


def _ask(model, prompt, images, schema, report):
    raw = connectors._request(
        connectors.ROUTES["ollama"],
        "",
        "/api/chat",
        {
            "model": model,
            "stream": False,
            "format": schema,
            "messages": [{"role": "user", "content": prompt, "images": images}],
            "options": {"seed": 42, "temperature": 0, "num_predict": 480},
        },
    )
    if raw.get("done_reason") == "length":
        raise ValueError("Incomplete visible-action response.")
    return report.model_validate_json(raw["message"]["content"])


def _phase_schema(indices):
    schema = Comparison.model_json_schema()
    # Source numbers must be from the labelled panels and span the whole timeline.
    thirds = [
        indices[len(indices) * i // 3 : len(indices) * (i + 1) // 3] for i in range(3)
    ]
    for name, phase in zip(("beginning", "middle", "ending"), thirds):
        template = schema["$defs"]["Witness"]
        schema["properties"][name] = {
            **template,
            "properties": {
                **template["properties"],
                "frame": {"type": "integer", "enum": phase},
            },
        }
    return schema, thirds


_INVENTORY_PROMPT = (
    "Describe just these pictures in chronological order, like a silent-film continuity log. "
    "There is no story supplied. The three attached images are three individual full frames in order, "
    "from the beginning, middle and end. Describe what occupies the frame at the beginning, middle "
    "and end; include object shape/color, number of visible participants and contact if legible. "
    "Say what enters, moves, turns or changes relative to a fixed part of the scene. Distinguish camera "
    "movement and reframing from movement of a subject. Use plain short statements. Avoid guessing names, "
    "hidden actions, forces or intention."
)

_COMPARE_PROMPT = (
    "Audit the visible delivery of the proposed shot. In the opening, middle and ending fields, pick "
    "a labelled frame from each third of the LARGE panels. Image one is an individual opening frame. "
    "Image two is a chronological overview and image three enlarges selected frames. Every panel is a "
    "different time; a matrix of panels is never an array of objects. Describe the ACTUAL configuration at "
    "each, even when it is a different scene. Compare those with the full overview to catch short events. "
    "Identify a concrete difference or agreement specifically for the expected visible evidence.\n"
    "Separate composition/action from fine physics. When the composition is legible and repeatedly depicts "
    "a different subject/activity, the necessary actors are cropped out, the subject stays in the wrong "
    "state despite a required change, or the action/result is visibly omitted, record that particular "
    "mismatch. A clear view of empty pavement in a shot requiring someone to cross it is evidence of an "
    "omitted crossing. Only use omission when you can name the visible alternative or stable state across "
    "the sequence. Do not infer a missing event just because three isolated pictures miss it. For a static "
    "requirement an unchanged subject can be correct. If the right visible activity is plausible and only "
    "contact depth, count, clearance, force or a fine detail is hidden, state exactly what cannot be judged. "
    "If a transition might occur under a natural occlusion, report uncertainty for the hidden detail. Natural "
    "occlusion still requires a readable return when the brief specifically requests the subject to emerge. "
    "Strong support requires the visible beginning, event and outcome. A camera move is not object motion. "
    "The inventory below was recorded without the intended shot. Verify against the actual images. Avoid "
    "claiming a violation of physics solely because a requested demonstration is missing.\n"
)


def _decision(model, instruction, inventory, comparison):
    cue = (
        instruction.partition("Expected visible evidence: ")[2].split("\n", 1)[0]
        or instruction
    )
    prompt = (
        "Classify a physical shot review by the evidence of the visible action. Answer with one letter. "
        "M = the concrete contents described by the observer demonstrate a mismatch with the required "
        "visible action or result. A readable different subject or an unchanged subject despite required "
        "motion qualifies. S = the actual described subject, action and result demonstrate that expectation. "
        "U = unresolved. Use U when the physical detail may be present but obscured, when only a camera/style "
        "direction was missed, or when descriptions and cited images cannot decide. The expected primary "
        "visible evidence takes precedence over incidental requirements. Never infer hidden physics. "
        "Decide from concrete descriptions rather than repeating an observer's confidence language. "
        "Here is the primary expectation:\n"
        + cue
        + "\nHere is the blind shot description:\n"
        + inventory.model_dump_json()
        + "\nHere is the frame comparison:\n"
        + comparison.model_dump_json()
        + "\nRespond only M, S or U."
    )
    raw = connectors._request(
        connectors.ROUTES["ollama"],
        "",
        "/api/chat",
        {
            "model": model,
            "stream": False,
            "messages": [{"role": "user", "content": prompt}],
            "options": {"seed": 42, "temperature": 0, "num_predict": 5},
        },
    )
    decision = raw["message"]["content"].strip().removesuffix(".")
    if decision not in {"M", "S", "U"}:
        raise ValueError("Invalid visible-action classification.")
    return {"M": "missing", "S": "supported", "U": "unverified"}[decision]


def assess_family(frames, instruction, model):
    """Freeze a pixel-only inventory before exposing the brief to the comparison pass."""
    all_indices = _spread(len(frames), MAX_OVERVIEW_FRAMES)
    anchors = _spread(len(frames), 9)
    evidence = {
        "revision": REVISION,
        "overview_frames": all_indices,
        "detail_frames": anchors,
        "status": "unverified",
        "findings": [],
    }
    if len(anchors) < 3:
        return {
            **evidence,
            "reason": "Too few distinct time points to compare the action.",
        }
    overview = _sheet(frames, all_indices, (160, 90), min(8, len(all_indices)))
    detail = _sheet(frames, anchors, (384, 216), 3)
    blind_images = [
        _sheet(frames, [i], (512, 288), 1)
        for i in (anchors[0], anchors[len(anchors) // 2], anchors[-1])
    ]
    images = [blind_images[0], overview, detail]
    try:
        inventory = _ask(
            model,
            _INVENTORY_PROMPT,
            blind_images,
            Inventory.model_json_schema(),
            Inventory,
        )
        evidence["blind_inventory"] = inventory.model_dump()
        schema, thirds = _phase_schema(anchors)
        comparison = _ask(
            model,
            _COMPARE_PROMPT
            + f"Requested shot:\n{instruction}\n"
            + f"Blind inventory:\n{inventory.model_dump_json()}\n"
            + f"Beginning, middle and ending large-panel labels respectively: {thirds}.",
            images,
            schema,
            Comparison,
        )
        witnesses = [comparison.beginning, comparison.middle, comparison.ending]
        if any(w.frame not in phase for w, phase in zip(witnesses, thirds)):
            raise ValueError("Comparison cited a frame outside the displayed phase.")
        evidence["comparison"] = comparison.model_dump()
        status = _decision(model, instruction, inventory, comparison)
    except (KeyError, TypeError, ValueError) as exc:
        return {
            **evidence,
            "error": f"Invalid or incomplete visual evidence ({type(exc).__name__}).",
        }
    if status != "missing":
        return {**evidence, "status": status}
    # For long shots a sampled overview can overlook a short-lived action. Do not make
    # a whole-shot omission finding from that sample alone.
    if len(all_indices) < len(frames):
        return {
            **evidence,
            "reason": "Sampled timeline leaves possible unseen event frames.",
        }
    finding = {
        "category": "action",
        "severity": "major",
        "description": (
            f"{comparison.difference_or_agreement} "
            + " ".join(f"F{w.frame}: {w.visible}" for w in witnesses)
        ),
        "evidence_frames": [w.frame for w in witnesses],
    }
    return {**evidence, "status": "missing", "findings": [finding]}


def merge_family(assessment, evidence):
    """Keep the comparison visible separately from local anomaly or force estimates."""
    additions = [
        {
            **finding,
            "start_frame": n,
            "end_frame": n,
            "origin": "visible_action_comparison",
        }
        for finding in evidence["findings"]
        for n in finding["evidence_frames"]
    ]
    findings = [*assessment["findings"], *additions]
    affected = {
        n for f in findings for n in range(f["start_frame"], f["end_frame"] + 1)
    }
    return dict(
        assessment,
        family_evidence=evidence,
        findings=findings,
        affected_frames=len(affected),
        mistake_ratio=len(affected) / assessment["frame_count"],
    )
