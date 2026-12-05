"""Review decoded shot frames and count the union of visible defect intervals."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import subprocess
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..providers import _allow, connectors
from ..providers.assets import _decode
from .action_review import assess_action, merge_action
from .grip_review import REVISION as HANDOFF_REVISION, assess_handoff
from .media_io import _probe
from .shot_repair import _picture
from .temporal_stability import contrast_drift_events, temporal_findings
from .temporal_visibility import assess_visibility
from . import family_review, tracked_review


WINDOW_REVISION = "shot-frame-review-v4"
SAVED_ACTION_REVISION = "shot-frame-review-v5"
REVIEW_REVISION = "shot-frame-review-v6"
MAX_FRAMES = 1200
WINDOW = 8


class VisualFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: Literal[
        "anatomy",
        "contact",
        "object_continuity",
        "motion",
        "scene_continuity",
        "action",
    ]
    start_frame: int
    end_frame: int
    severity: Literal["minor", "major", "critical"]
    description: str = Field(min_length=4, max_length=600)
    transition_frames: tuple[int, int] | None = None


class WindowReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    verdict: Literal["clear", "defect", "uncertain"]
    observation: str = Field(min_length=4, max_length=600)
    findings: list[VisualFinding] = Field(max_length=24)
    uncertain_frames: list[int] = Field(max_length=WINDOW)


def _runs(numbers):
    result = []
    for n in sorted(set(numbers)):
        if result and result[-1][1] + 1 == n:
            result[-1][1] = n
        else:
            result.append([n, n])
    return result


def _region_view(image, region):
    if not region:
        return image
    w, h = image.size
    return image.crop(
        (
            math.floor(region[0] * w),
            math.floor(region[1] * h),
            math.ceil(region[2] * w),
            math.ceil(region[3] * h),
        )
    )


def _blend_hints(samples, fps, frame_times=None):
    """Queue intermediate exposures resembling two poses. Actual motion blur can do this too."""
    stride = max(1, round(fps * 0.125))
    flagged = []
    for i in range(1, len(samples) - 1):
        if frame_times:
            before = bisect_right(frame_times, frame_times[i] - 0.125) - 1
            after = bisect_left(frame_times, frame_times[i] + 0.125)
        else:
            before, after = i - stride, i + stride
        if before < 0 or after >= len(samples):
            continue
        endpoints = zip(samples[before], samples[i], samples[after])
        # Concentrate on pixels that changed substantially between the two poses.
        deltas = [(c - a, b - a) for a, b, c in endpoints if abs(c - a) >= 40]
        if len(deltas) < max(32, len(samples[i]) * 0.02):
            continue
        brightened = sum(d > 0 for d, _ in deltas)
        if min(brightened, len(deltas) - brightened) < len(deltas) / 8:
            continue  # A uniform exposure ramp does not establish a moving contour.
        energy = sum(d * d for d, _ in deltas)
        mix = sum(d * b for d, b in deltas) / energy
        if not 0.25 <= mix <= 0.75:
            continue
        error = sum((b - mix * d) ** 2 for d, b in deltas)
        intermediate = sum(min(abs(b), abs(b - d)) >= 12 for d, b in deltas)
        if error <= energy / 9 and intermediate >= len(deltas) / 2:
            flagged.append(i)
    return [
        {
            "category": "possible_blended_motion",
            "severity": "minor",
            "start_frame": start,
            "end_frame": end,
            "description": "Changing contours resemble a blend of earlier and later poses. Inspect for ghosting or natural motion blur.",
        }
        for start, end in _runs(flagged)
    ]


def _technical(frames, fps, *, check_blends, region, timing):
    picture_digest = hashlib.sha256()
    digests = []
    samples = []
    thumbnails = []
    exact_repeats = set()
    previous = None
    for index, path in enumerate(frames):
        with Image.open(path) as image:
            picture_digest.update(f"{image.width}x{image.height}:".encode())
            rgb = image.convert("RGB").tobytes()
            picture_digest.update(rgb)
            if check_blends:
                current = (image.size, hashlib.sha256(rgb).digest())
                if current == previous:
                    exact_repeats.add(index)
                previous = current
            gray = image.convert("L").resize((128, 72), Image.Resampling.BOX)
            thumbnails.append(gray)
            if check_blends:
                roi = (
                    _region_view(image, region)
                    .convert("L")
                    .resize((128, 72), Image.Resampling.BOX)
                )
                samples.append(roi.tobytes())
            digests.append(hashlib.sha256(gray.tobytes()).digest())

    frame_times = timing.get("frame_times")
    findings = temporal_findings(thumbnails, fps, frame_times)
    repeated = [i for i in range(1, len(frames)) if digests[i] == digests[i - 1]]
    for first, last in _runs(repeated):
        if frame_times:
            end = (
                frame_times[last + 1]
                if last + 1 < len(frames)
                else timing["duration_seconds"]
            )
            repeated_seconds = end - frame_times[first]
        else:
            repeated_seconds = (last - first + 1) / fps
        if repeated_seconds >= 0.5:
            findings.append(
                {
                    "category": "freeze",
                    "severity": "major",
                    "start_frame": first,
                    "end_frame": last,
                    "description": "The decoded luminance image repeats for at least half a second during the motion shot.",
                }
            )
    hints = _blend_hints(samples, fps, frame_times)
    for event in contrast_drift_events(thumbnails, fps, frame_times):
        if event["category"] == "endpoint_contrast_drift":
            hints.append(event)
        else:
            findings.append(event)
    return findings, picture_digest.hexdigest(), hints, exact_repeats


def _vision_model():
    route = connectors.ROUTES["ollama"]
    _allow(route)
    model = os.getenv("STUDIO_OLLAMA_VISION_MODEL", "qwen3-vl:8b-instruct")
    if not model or len(model) > 128 or model.casefold().endswith("cloud"):
        raise ValueError("Select an installed local vision model.")
    if "vision" not in connectors.check_model(route, model, ""):
        raise ValueError("The configured local reviewer requires vision support.")
    tags = connectors._request(route, "", "/api/tags").get("models", [])
    names = {model, model + ":latest"}
    digest = next(
        (
            t.get("digest")
            for t in tags
            if t.get("name") in names or t.get("model") in names
        ),
        None,
    )
    if not digest:
        raise ValueError("Could not identify the installed visual review weights.")
    return model, digest


def _paste(sheet, path, box, region=None):
    with Image.open(path) as image:
        image = _region_view(image, region)
        x, y, width, height = box
        image = ImageOps.contain(image, (width, height), Image.Resampling.LANCZOS)
        sheet.paste(
            image, (x + (width - image.width) // 2, y + (height - image.height) // 2)
        )


def _window_image(frames, first, last, region):
    indices = list(range(max(0, first - 1), min(len(frames), last + 2)))
    width, height = 384, 216
    row_height = height + 20
    header = 132
    rows = math.ceil(len(indices) / 3)
    sheet = Image.new("RGB", (3 * width, header + rows * row_height), "#151515")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=16)
    for col, idx in enumerate((first, (first + last) // 2, last)):
        _paste(sheet, frames[idx], (col * width, 0, width, header - 20))
        draw.text(
            (col * width + 5, header - 17),
            f"Context | frame {idx}",
            fill="white",
            font=font,
        )
    for i, idx in enumerate(indices):
        x, y = (i % 3) * width, header + (i // 3) * row_height
        _paste(sheet, frames[idx], (x, y, width, height), region)
        label = f"Frame {idx}" + (" (context)" if idx < first or idx > last else "")
        draw.text((x + 5, y + height), label, fill="white", font=font)
    output = BytesIO()
    sheet.save(output, "JPEG", quality=91)
    return base64.b64encode(output.getvalue()).decode("ascii")


class InvalidWindow(ValueError):
    """The reviewer returned no usable evidence for this interval."""


def _visual_window(frames, first, last, instruction, region, model, exact_repeats=()):
    pairs = [
        f"{n - 1}/{n}"
        for n in sorted(exact_repeats)
        if max(1, first) <= n <= min(len(frames) - 1, last + 1)
    ]
    repeat_note = (
        f"Full review images match exactly for these frame pairs: {', '.join(pairs)}. "
        "They can show a static defect but cannot show a change between the matching images. "
        if pairs
        else ""
    )
    detail = (
        "Where hands meet a cup, trace the same palm, thumb, exposed fingertips, rim and gaps "
        "through contact and release. Distinguish support from two people touching it. "
        if tracked_review.is_cup_brief(instruction)
        else "Where a hand is visible, trace the same palm and each exposed contour before judging anatomy. "
    )
    prompt = (
        f"Inspect adjacent native frames {first}–{last} in reading order. The top strip shows the full "
        "scene. The larger panels include one context frame where available. Name the actual visible "
        "subject and a fixed scene reference. Describe the subject's position, orientation, contact and "
        "appearance relative to that reference. Distinguish subject movement from camera travel. "
        "A requested action may happen elsewhere in the shot. Flag a local physical fault only when "
        "the displayed pixels show it. Ordinary occlusion, blur and motion are plausible. "
        + detail
        + "Choose clear for no localized defect, with empty findings and uncertain_frames. Choose "
        "uncertain for unresolved visible detail and list those frames. Choose defect for a specific "
        "observable fault and cite the affected object or body part. For a change, supply "
        "transition_frames=[earlier,later] identifying the two panels. Use null for a static flaw. "
        "Never count a hidden digit as missing. Use critical for a broken main action, major for "
        "disrupted continuity and minor for a cosmetic flaw. Give each observation in one short "
        "sentence. The shot brief describes intentions and cannot establish what the frames show.\n"
        + repeat_note
        + instruction
    )
    schema = WindowReport.model_json_schema()
    finding = schema["$defs"]["VisualFinding"]
    finding["required"].append("transition_frames")
    allowed = list(range(first, last + 1))
    for field in ("start_frame", "end_frame"):
        finding["properties"][field]["enum"] = allowed
    schema["properties"]["uncertain_frames"]["items"]["enum"] = allowed
    response = connectors._request(
        connectors.ROUTES["ollama"],
        "",
        "/api/chat",
        {
            "model": model,
            "stream": False,
            "format": schema,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                    "images": [_window_image(frames, first, last, region)],
                }
            ],
            "options": {"temperature": 0, "seed": 42, "num_predict": 1500},
        },
    )
    try:
        if response.get("done_reason") == "length":
            raise ValueError()
        result = WindowReport.model_validate_json(response["message"]["content"])
        if any(not first <= n <= last for n in result.uncertain_frames):
            raise ValueError()
        if any(
            not first <= f.start_frame <= f.end_frame <= last for f in result.findings
        ):
            raise ValueError()
    except (KeyError, TypeError, ValueError, ValidationError):
        raise InvalidWindow(
            f"The visual reviewer returned an incomplete or invalid assessment for frames {first}–{last}."
        ) from None
    contradictory = (
        (result.verdict == "clear" and (result.findings or result.uncertain_frames))
        or (result.verdict == "defect" and not result.findings)
        or (result.verdict == "uncertain" and not result.uncertain_frames)
    )
    if contradictory:
        return WindowReport(
            verdict="uncertain",
            observation="The model's verdict and evidence disagree.",
            findings=[],
            uncertain_frames=list(range(first, last + 1)),
        )
    return result


def _check_transition_evidence(result, repeated, first, last, frame_count):
    """Check cited visual transitions against the exact RGB rasters supplied to the critic."""
    supported = []
    uncertain = set(result.uncertain_frames)
    removed = False
    for finding in result.findings:
        pair = finding.transition_frames
        if pair is not None:
            left, right = pair
            # One adjoining frame on each side is included for context on the sheet.
            valid = (
                max(0, first - 1) <= left < right <= min(frame_count - 1, last + 1)
                and left <= finding.end_frame
                and finding.start_frame <= right
            )
            if not valid or all(n in repeated for n in range(left + 1, right + 1)):
                uncertain.update(range(finding.start_frame, finding.end_frame + 1))
                removed = True
                continue
        supported.append(finding)
    if removed:
        return WindowReport(
            verdict="defect" if supported else "uncertain",
            observation="At least one claimed transition cited identical review images or an invalid frame pair.",
            findings=supported,
            uncertain_frames=sorted(uncertain),
        )
    return result


def _scene_signature(frames):
    # Sparse, full-frame color/layout evidence remains independent of the defect-review crop.
    indices = sorted({round(i * (len(frames) - 1) / 8) for i in range(9)})
    tiles = []
    for i in indices:
        with Image.open(frames[i]) as frame:
            spatial = (
                frame.convert("RGB")
                .resize((8, 6), Image.Resampling.BOX)
                .convert("YCbCr")
            )
            tiles.append(base64.b64encode(spatial.tobytes()).decode("ascii"))
    return {"method": "spatial-ycbcr-v1", "frame_indices": indices, "tiles": tiles}


def _different_scene_sample(a, b):
    # Correlation compares coarse placement of light/dark regions despite exposure changes.
    luma_a, luma_b = a[::3], b[::3]
    n = len(luma_a)
    mean_a, mean_b = sum(luma_a) / n, sum(luma_b) / n
    delta_a = [y - mean_a for y in luma_a]
    delta_b = [y - mean_b for y in luma_b]
    sd_a = math.sqrt(sum(y * y for y in delta_a) / n)
    sd_b = math.sqrt(sum(y * y for y in delta_b) / n)
    chroma_shift = (
        sum(
            math.hypot(a[i + 1] - b[i + 1], a[i + 2] - b[i + 2])
            for i in range(0, len(a), 3)
        )
        / n
    )
    if min(sd_a, sd_b) < 6:
        return max(sd_a, sd_b) >= 24 or chroma_shift >= 40
    correlation = sum(u * v for u, v in zip(delta_a, delta_b)) / (n * sd_a * sd_b)
    return (correlation < 0.5 and chroma_shift >= 24) or (
        correlation < 0.05 and min(sd_a, sd_b) >= 20
    )


def compare_scene_signatures(reference_signature, candidate_signature):
    """Flag a persistent large change to a shot's layout/palette for editorial review."""
    invalid = {
        "requires_review": True,
        "sample_count": 0,
        "changed_samples": 0,
        "changed_frame_indices": [],
        "reason": "Scene-preservation evidence is missing or incompatible.",
    }
    try:
        a, b = reference_signature, candidate_signature
        indices = a["frame_indices"]
        if (
            a["method"] != "spatial-ycbcr-v1"
            or b["method"] != a["method"]
            or b["frame_indices"] != indices
            or not 1 <= len(indices) <= 9
            or len(a["tiles"]) != len(indices)
            or len(b["tiles"]) != len(indices)
        ):
            return invalid
        changed = []
        for i, left, right in zip(indices, a["tiles"], b["tiles"]):
            pair = [base64.b64decode(v, validate=True) for v in (left, right)]
            if any(len(tile) != 8 * 6 * 3 for tile in pair):
                return invalid
            if _different_scene_sample(*pair):
                changed.append(i)
    except (KeyError, TypeError, ValueError):
        return invalid
    flagged = len(changed) * 3 >= len(indices) * 2
    return {
        "requires_review": flagged,
        "sample_count": len(indices),
        "changed_samples": len(changed),
        "changed_frame_indices": changed,
        "reason": "The original shot's broad layout or palette changed across most samples."
        if flagged
        else "No persistent gross change in the sampled layout and palette.",
    }


def _frame_timing(path, count):
    picture = _picture(path)
    times = picture["times"]
    if len(times) != count:
        raise ValueError("Decoded frame count differs from the presentation timeline.")
    offsets = [t - times[0] for t in times]
    duration = picture["duration"]
    # Canonical exact fractions compare equivalent timestamps across container time bases.
    key = ";".join(str(t) for t in [*offsets, duration]).encode("ascii")
    fps = count / duration
    timing = {
        "fps": float(fps),
        "duration_seconds": float(duration),
        "timing_signature": hashlib.sha256(key).hexdigest(),
    }
    if any(t * fps != i for i, t in enumerate(offsets)):
        timing["frame_times"] = [float(t) for t in offsets]
    return timing


def _signature(revision, mode, model, digest, region, instruction, handoff):
    data = [revision, mode, model, digest, region, instruction]
    if handoff:
        data.append(HANDOFF_REVISION)
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


@contextmanager
def _decoded_frames(path, stream):
    with TemporaryDirectory(prefix="studio-frame-review-") as directory:
        root = Path(directory)
        _decode(
            path,
            [
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                "scale='min(960,iw)':'min(960,ih)':force_original_aspect_ratio=decrease",
                "-fps_mode",
                "passthrough",
                "-frames:v",
                str(MAX_FRAMES + 1),
                "-q:v",
                "2",
                str(root / "%06d.jpg"),
            ],
            subprocess.DEVNULL,
            timeout=120,
        )
        frames = sorted(root.glob("*.jpg"))
        count = len(frames)
        if not 1 <= count <= MAX_FRAMES:
            raise ValueError(
                f"Frame review accepts a single shot of 1 to {MAX_FRAMES} frames."
            )
        declared = stream.get("nb_frames")
        if declared and str(declared).isdigit() and int(declared) != count:
            raise ValueError(
                "Decoded frame count differs from the stream's declared frame count."
            )
        yield frames


def review_frames(
    path: Path,
    *,
    instruction: str = "",
    mode: Literal["technical", "visual"] = "visual",
    review_handoff: bool = False,
    region: tuple[float, float, float, float] | None = None,
    check_active: Callable[[], None] | None = None,
) -> dict:
    """Review all displayed frames. Intervals are inclusive and overlapping findings count once."""
    if (
        mode not in ("technical", "visual")
        or not isinstance(instruction, str)
        or len(instruction) > 16000
    ):
        raise ValueError(
            "Choose technical or visual review and directions up to 16,000 characters."
        )
    if review_handoff and mode != "visual":
        raise ValueError("A handoff needs visual review.")
    if region is not None:
        if (
            len(region) != 4
            or any(not math.isfinite(v) for v in region)
            or not 0 <= region[0] < region[2] <= 1
            or not 0 <= region[1] < region[3] <= 1
        ):
            raise ValueError(
                "Review region must be normalized left, top, right, bottom coordinates."
            )
        region = tuple(float(v) for v in region)

    if check_active:
        check_active()
    path = Path(path).resolve(strict=True)
    stream = next(
        (s for s in _probe(path)["streams"] if s["codec_type"] == "video"), None
    )
    if not stream:
        raise ValueError("A video stream is required for frame review.")
    model, digest = _vision_model() if mode == "visual" else (None, None)
    signature = _signature(
        REVIEW_REVISION, mode, model, digest, region, instruction, review_handoff
    )

    use_tracks = (
        review_handoff
        and tracked_review.is_cup_brief(instruction)
        and tracked_review.tracking_enabled()
    )
    uncertain = set()
    windows = []
    handoff = None
    visibility = None
    action = None
    family = None
    with _decoded_frames(path, stream) as frames:
        count = len(frames)
        timing = _frame_timing(path, count)
        scene_signature = _scene_signature(frames)
        findings, picture_hash, hints, exact_repeats = _technical(
            frames,
            timing["fps"],
            check_blends=mode == "visual",
            region=region,
            timing=timing,
        )
        for hint in hints:
            uncertain.update(range(hint["start_frame"], hint["end_frame"] + 1))

        if mode == "visual":
            for first in range(0, count, WINDOW):
                if check_active:
                    check_active()
                last = min(count - 1, first + WINDOW - 1)
                attempts = 1
                try:
                    result = _visual_window(
                        frames, first, last, instruction, region, model, exact_repeats
                    )
                except InvalidWindow:
                    # Retry only this interval. Valid windows keep their own observations.
                    try:
                        result = _visual_window(
                            frames,
                            first,
                            last,
                            instruction
                            + "\nRetry this interval. Use one short observation, "
                            "valid frame labels and a complete report.",
                            region,
                            model,
                            exact_repeats,
                        )
                    except InvalidWindow as exc:
                        uncertain.update(range(first, last + 1))
                        windows.append(
                            dict(
                                start_frame=first,
                                end_frame=last,
                                verdict="unassessed",
                                attempts=2,
                                observation=str(exc),
                            )
                        )
                        continue
                    attempts = 2
                result = _check_transition_evidence(
                    result, exact_repeats, first, last, count
                )
                findings.extend(
                    f.model_dump(mode="json", exclude_none=True)
                    for f in result.findings
                )
                uncertain.update(result.uncertain_frames)
                windows.append(
                    {
                        "start_frame": first,
                        "end_frame": last,
                        "verdict": result.verdict,
                        "observation": result.observation,
                        "attempts": attempts,
                    }
                )

        if mode == "visual":
            if check_active:
                check_active()
            times = timing.get("frame_times") or [
                i / timing["fps"] for i in range(count)
            ]
            visibility = assess_visibility(frames, times, model)
            findings.extend(visibility["findings"])

        if review_handoff and not use_tracks:
            if check_active:
                check_active()
            times = timing.get("frame_times") or [
                n / timing["fps"] for n in range(count)
            ]
            handoff = assess_handoff(
                frames,
                times,
                model=model,
                region=region,
                instruction=instruction,
                check_active=check_active,
            )
            if handoff["status"] != "supported":
                # A missing grasp is an action-level obligation, not a count of bad frames.
                # Retake the complete action; the diagnostic does not localize every bad pixel.
                hints.append(
                    dict(
                        category="action",
                        severity="critical",
                        start_frame=0,
                        end_frame=count - 1,
                        description=handoff["direction"],
                        origin="handoff_review",
                    )
                )

        if mode == "visual" and instruction.strip():
            if check_active:
                check_active()
            action = assess_action(frames, instruction, windows, model, exact_repeats)
            if check_active:
                check_active()
            family = family_review.assess_family(frames, instruction, model)

    if windows and all(w["verdict"] == "unassessed" for w in windows):
        raise InvalidWindow(
            "The visual reviewer returned an invalid assessment for every frame window."
        )

    affected = {
        i for f in findings for i in range(f["start_frame"], f["end_frame"] + 1)
    }
    assessment = {
        "frame_count": count,
        **timing,
        "width": stream["width"],
        "height": stream["height"],
        "mode": mode,
        "model": model,
        "model_digest": digest,
        "review_signature": signature,
        "picture_sha256": picture_hash,
        "scene_signature": scene_signature,
        "revision": REVIEW_REVISION,
        "region": region,
        "visual_reviewed": mode == "visual",
        **({"handoff_evidence": handoff} if handoff is not None else {}),
        **({"visibility_evidence": visibility} if visibility is not None else {}),
        "findings": findings,
        "review_hints": hints,
        "affected_frames": len(affected),
        "mistake_ratio": len(affected) / count,
        "unassessed_frames": len(uncertain),
        "unassessed_ranges": _runs(uncertain),
        "windows": windows,
    }
    if action is not None:
        assessment = merge_action(assessment, action)
    if family is not None:
        assessment = family_review.merge_family(assessment, family)
    if use_tracks:
        evidence = tracked_review.review_tracked_handoff(
            path, check_active=check_active
        )
        assessment = tracked_review.merge_tracked_handoff(assessment, evidence)
    return assessment


def rescore_saved_review(
    path: Path, prior: dict, *, expected_video_sha256: str
) -> dict:
    """Reuse verified v4 local windows and run the production whole-shot reviewer on the pixels."""
    path = Path(path).resolve(strict=True)
    with path.open("rb") as source:
        video_hash = hashlib.file_digest(source, "sha256").hexdigest()
    if video_hash != expected_video_sha256:
        raise ValueError("Saved review video hash differs from the supplied video.")
    if (
        prior.get("mode") != "visual"
        or not prior.get("visual_reviewed")
        or prior.get("revision") != WINDOW_REVISION
        or prior.get("window_frames") != WINDOW
    ):
        raise ValueError("A completed, compatible v4 visual window review is required.")
    instruction = prior.get("review_instruction")
    if (
        not isinstance(instruction, str)
        or not instruction.strip()
        or len(instruction) > 16000
    ):
        raise ValueError(
            "Saved visual review requires its original, non-empty shot direction."
        )
    model, digest = _vision_model()
    if (model, digest) != (prior.get("model"), prior.get("model_digest")):
        raise ValueError(
            "Active reviewer weights differ from the saved window reviewer."
        )
    region = prior.get("region")
    handoff = prior.get("handoff_evidence")
    if handoff is not None and handoff.get("revision") != HANDOFF_REVISION:
        raise ValueError("The saved handoff review uses another revision.")
    args = ("visual", model, digest, region, instruction, handoff is not None)
    if _signature(WINDOW_REVISION, *args) != prior.get("review_signature"):
        raise ValueError("Saved review direction or window configuration changed.")
    stream = next(
        (s for s in _probe(path)["streams"] if s["codec_type"] == "video"), None
    )
    if not stream:
        raise ValueError("A video stream is required for whole-shot review.")
    with _decoded_frames(path, stream) as frames:
        count = len(frames)
        timing = _frame_timing(path, count)
        windows = prior["windows"]
        covered = [(w["start_frame"], w["end_frame"]) for w in windows]
        if covered != [
            (i, min(count - 1, i + WINDOW - 1)) for i in range(0, count, WINDOW)
        ]:
            raise ValueError("Saved frame windows do not cover the delivered video.")
        _, picture_hash, _, repeated = _technical(
            frames, timing["fps"], check_blends=True, region=region, timing=timing
        )
        if (
            picture_hash != prior["picture_sha256"]
            or count != prior["frame_count"]
            or timing["timing_signature"] != prior["timing_signature"]
        ):
            raise ValueError(
                "The original and current decoded raster or timeline differs."
            )
        action = assess_action(frames, instruction, windows, model, repeated)
    base = dict(
        prior,
        revision=SAVED_ACTION_REVISION,
        review_signature=_signature(SAVED_ACTION_REVISION, *args),
        reused_window_signature=prior["review_signature"],
        window_revision=WINDOW_REVISION,
    )
    return merge_action(base, action)
