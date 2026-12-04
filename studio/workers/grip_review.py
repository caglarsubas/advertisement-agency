"""Collect frame-local observations of a handoff and check their physical sequence."""

from __future__ import annotations

import base64
import math
from bisect import bisect_left
from io import BytesIO
from typing import Literal

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field

from ..providers import connectors

REVISION = "handoff-contact-v3"
PANELS = 12
SECURE = {"opposed_contacts", "supports_base", "hooked_rim_or_handle"}
DIRECTIONS = {
    "grip_topology": "Show the receiver approaching with space for the object, then closing their fingers around its actual surface. Keep at least one supporting contact visible.",
    "shared_support": "Keep both working hands in view as the receiver establishes a grip before the giver lifts their supporting fingers away.",
    "solo_carry": "After release, show the same object moving in the receiver's established grip, with a visible gap from the giver.",
}


class Pose(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    frame: int
    receiver: Literal[
        "open_before_contact",
        "closing_around_object",
        "opposed_contacts",
        "supports_base",
        "hooked_rim_or_handle",
        "fist_beside_object",
        "clear_of_object",
        "unresolved",
    ]
    giver: Literal["still_supporting", "separated", "unresolved"]
    travel: Literal["moves_with_receiver", "slips_from_receiver", "unresolved"]
    observation: str = Field(min_length=4, max_length=320)


def _sample(times, first, last):
    count = min(last - first + 1, PANELS)
    if last - first + 1 == count:
        return list(range(first, last + 1))
    targets = [
        times[first] + (times[last] - times[first]) * n / (count - 1)
        for n in range(count)
    ]
    return sorted({first, last, *(bisect_left(times, t, first, last) for t in targets)})


def _observe(frames, times, indices, region, model, instruction, check_active=None):
    # Import here because the frame review worker calls this optional assessment.
    from .frame_review import _paste

    poses = []
    for pos, i in enumerate(indices):
        if check_active:
            check_active()
        previous = indices[pos - 1] if pos else max(0, i - 1)
        sheet = Image.new("RGB", (960, 520), "#171717")
        draw = ImageDraw.Draw(sheet)
        font = ImageFont.load_default(size=16)
        for col, (label, idx) in enumerate(
            (("Start", 0), ("Earlier", previous), ("End", len(frames) - 1))
        ):
            _paste(sheet, frames[idx], (col * 320, 0, 320, 157))
            draw.text((col * 320 + 4, 158), f"{label} context F{idx}", font=font)
        _paste(sheet, frames[i], (0, 186, 400, 300))
        _paste(sheet, frames[i], (400, 186, 560, 300), region)
        draw.text((4, 489), f"Current view F{i} at {times[i]:.3f} s", font=font)
        draw.text((404, 489), f"Current detail F{i}", font=font)
        data = BytesIO()
        sheet.save(data, "JPEG", quality=92)
        prompt = (
            f"Inspect ONLY current frame {i} in the bottom two images. Start/end context identifies "
            "the actors: the receiver is the person taking the object from the giver. Trace their "
            "working hands back to their wrists. Describe in one short sentence where each hand "
            "touches the object and any visible gaps. Choose open_before_contact for a gap AND "
            "an open aperture large enough to admit the object. closing_around_object needs visible "
            "narrowing around the object compared with the earlier context. opposed_contacts needs "
            "the object visibly between opposing receiver hand surfaces. supports_base needs the "
            "receiver's contact beneath it, hooked_rim_or_handle needs an engaged hook. "
            "fist_beside_object needs evidence of the fingers curled into the palm beside the object "
            "without support from that hand. Adjacent knuckles, common motion, and hidden contacts "
            "are insufficient to establish either a fist or a wrap. If unsure choose unresolved. "
            "The giver is still_supporting only when touching; choose separated when a gap is visible. "
            "Assess travel from the earlier to the current frame. Use unresolved if the movement "
            "or either person's identity is unclear. Do not assume the intended action occurred.\n"
            f"Brief: {instruction[:1800]}"
        )
        response = connectors._request(
            connectors.ROUTES["ollama"],
            "",
            "/api/chat",
            {
                "model": model,
                "stream": False,
                "format": Pose.model_json_schema(),
                "messages": [
                    {
                        "role": "user",
                        "content": prompt,
                        "images": [base64.b64encode(data.getvalue()).decode("ascii")],
                    }
                ],
                "options": {"temperature": 0, "seed": 42, "num_predict": 400},
            },
        )
        if not isinstance(response, dict) or response.get("done_reason") == "length":
            raise ValueError("The grip reviewer returned an incomplete assessment.")
        pose = Pose.model_validate_json(response["message"]["content"])
        if pose.frame != i:
            raise ValueError("Grip evidence does not match the displayed frame labels.")
        poses.append(pose)
    return poses


def _check(status, description, *frames):
    return {"status": status, "description": description, "frames": list(frames)}


def _grade(poses, times):
    checks = {
        key: _check("unverified", direction) for key, direction in DIRECTIONS.items()
    }
    opened = closing = alone = None
    previous = None
    for pose in poses:
        n = pose.frame
        if pose.receiver == "fist_beside_object" and pose.giver == "separated":
            checks["grip_topology"] = _check("contradicted", pose.observation, n)
        elif pose.receiver == "open_before_contact":
            opened, closing = n, None
        elif pose.receiver == "closing_around_object" and opened is not None:
            closing = n
        elif (
            pose.receiver in SECURE
            and pose.giver == "still_supporting"
            and opened is not None
            and (
                closing is not None
                or (
                    pose.receiver in {"supports_base", "hooked_rim_or_handle"}
                    and previous is not None
                    and previous.frame + 1 == n
                    and previous.receiver == "open_before_contact"
                )
            )
            and checks["grip_topology"]["status"] == "unverified"
        ):
            checks["grip_topology"] = _check(
                "supported",
                pose.observation,
                opened,
                *([closing] if closing is not None else []),
                n,
            )
        if pose.receiver in {"clear_of_object", "fist_beside_object"}:
            opened = closing = None
        previous = pose

        if pose.giver == "separated" and pose.receiver in SECURE:
            if (
                alone is not None
                and times[n] - times[alone] >= 0.15 - 1e-9
                and pose.travel == "moves_with_receiver"
                and checks["solo_carry"]["status"] == "unverified"
            ):
                checks["solo_carry"] = _check("supported", pose.observation, alone, n)
            if alone is None:
                alone = n
        else:
            alone = None
        if pose.giver == "separated" and pose.travel == "slips_from_receiver":
            checks["solo_carry"] = _check("contradicted", pose.observation, n)

    for before, after in zip(poses, poses[1:]):
        if (
            before.giver == "still_supporting"
            and after.giver == "separated"
            and after.frame == before.frame + 1
        ):
            if before.receiver in SECURE and after.receiver in SECURE:
                if checks["shared_support"]["status"] == "unverified":
                    checks["shared_support"] = _check(
                        "supported", after.observation, before.frame, after.frame
                    )
            elif after.receiver in {"fist_beside_object", "clear_of_object"}:
                checks["shared_support"] = _check(
                    "contradicted", after.observation, before.frame, after.frame
                )
    # The three observations must describe a single, chronological handoff.
    grip, release, carry = (checks[key] for key in DIRECTIONS)
    if release["status"] == "supported":
        if grip["status"] == "supported" and grip["frames"][-1] > release["frames"][0]:
            checks["grip_topology"] = _check(
                "unverified",
                "The observed grip forms after the cited release.",
                *grip["frames"],
            )
        if carry["status"] == "supported" and carry["frames"][0] < release["frames"][1]:
            checks["solo_carry"] = _check(
                "unverified",
                "The observed lift precedes the cited release.",
                *carry["frames"],
            )
    if all(check["status"] == "supported" for check in checks.values()):
        last_shared = release["frames"][0]
        for pose in poses:
            if not grip["frames"][-1] <= pose.frame <= carry["frames"][-1]:
                continue
            giver = "still_supporting" if pose.frame <= last_shared else "separated"
            if pose.receiver not in SECURE or pose.giver != giver:
                status = (
                    "contradicted"
                    if pose.giver == "separated"
                    and pose.receiver in {"clear_of_object", "fist_beside_object"}
                    else "unverified"
                )
                checks["shared_support"] = _check(
                    status,
                    "The sampled contacts do not show the same grip continuing through the release and lift.",
                    pose.frame,
                )
                break
    return checks


def assess_handoff(
    frames, frame_times, *, model, region=None, instruction="", check_active=None
):
    """Assess the displayed frames using source times. Hidden contacts stay unverified."""
    checks = {k: _check("unverified", d) for k, d in DIRECTIONS.items()}
    evidence = {}
    details = ""
    try:
        if (
            not model
            or len(frames) < 3
            or len(frames) != len(frame_times)
            or any(not math.isfinite(t) for t in frame_times)
            or any(a >= b for a, b in zip(frame_times, frame_times[1:]))
        ):
            raise ValueError(
                "Grip review requires a vision model and increasing timestamps for each displayed frame."
            )
        if region is not None and (
            len(region) != 4
            or not (0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1)
        ):
            raise ValueError("Grip review requires a valid focus region.")

        def observe(indices):
            return _observe(
                frames, frame_times, indices, region, model, instruction, check_active
            )

        coarse = observe(_sample(frame_times, 0, len(frames) - 1))
        evidence = {p.frame: p for p in coarse}
        # Resolve the approach and the release with finer samples. A positive
        # release observation specifically needs consecutive displayed frames.
        windows = []
        for field, earlier, later in (
            ("receiver", {"open_before_contact"}, SECURE | {"closing_around_object"}),
            ("giver", {"still_supporting"}, {"separated"}),
        ):
            for a, b in zip(coarse, coarse[1:]):
                if getattr(a, field) in earlier and getattr(b, field) in later:
                    if b.frame > a.frame + 1 and (a.frame, b.frame) not in windows:
                        windows.append((a.frame, b.frame))
                    break
        for first, last in windows:
            for pose in observe(_sample(frame_times, first, last)):
                old = evidence.get(pose.frame)
                if old:
                    # Conflicting reads of the same pixels cannot supply a positive witness.
                    for field in ("receiver", "giver", "travel"):
                        if getattr(old, field) != getattr(pose, field):
                            setattr(pose, field, "unresolved")
                evidence[pose.frame] = pose
        checks = _grade([evidence[n] for n in sorted(evidence)], frame_times)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        details = (
            str(exc)
            if type(exc) is ValueError
            else f"Grip assessment incomplete ({type(exc).__name__})."
        )
    status = "supported"
    for priority in ("contradicted", "unverified"):
        if any(c["status"] == priority for c in checks.values()):
            status = priority
            break
    return {
        "revision": REVISION,
        "status": status,
        "checks": checks,
        "direction": " ".join(
            d for k, d in DIRECTIONS.items() if checks[k]["status"] != "supported"
        ),
        "details": details,
        "sampled_frames": sorted(evidence),
        "observations": [
            dict(evidence[n].model_dump(), seconds=frame_times[n])
            for n in sorted(evidence)
        ],
    }
