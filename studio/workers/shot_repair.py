"""Make new shot candidates from findings on a particular decoded parent take."""

from __future__ import annotations

import json
import os
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from .inference import generate_local
from .media_io import MEDIA_INPUT, _call, _ff, _hash


def _picture(path: Path) -> dict:
    raw = json.loads(
        _call(
            [
                "ffprobe",
                "-v",
                "error",
                *MEDIA_INPUT,
                "-select_streams",
                "v:0",
                "-show_frames",
                "-show_streams",
                "-show_entries",
                "stream=width,height,time_base,pix_fmt,sample_aspect_ratio,duration_ts:"
                "stream_side_data=rotation:frame=best_effort_timestamp,duration,pkt_duration",
                "-of",
                "json",
                path,
            ]
        ).stdout
    )
    if not raw.get("streams") or not raw.get("frames"):
        raise ValueError(
            "The repair parent and each candidate must contain decodable video frames."
        )
    stream = raw["streams"][0]
    rotation = (
        next(
            (
                float(d["rotation"])
                for d in stream.get("side_data_list", [])
                if "rotation" in d
            ),
            0,
        )
        % 360
    )
    tick = Fraction(stream["time_base"])
    times = [int(frame["best_effort_timestamp"]) * tick for frame in raw["frames"]]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError(
            "Shot repair requires increasing video presentation timestamps."
        )
    final = raw["frames"][-1]
    last = int(final.get("duration") or final.get("pkt_duration") or 0) * tick
    if not last:
        last = int(stream.get("duration_ts") or 0) * tick - (times[-1] - times[0])
    if last <= 0 and len(times) > 1:
        last = times[-1] - times[-2]
    if last <= 0:
        raise ValueError("The shot has no measurable video frame duration.")
    return dict(
        stream, times=times, duration=times[-1] - times[0] + last, rotation=rotation
    )


@lru_cache(maxsize=1)
def _has_display_rotation() -> bool:
    return "-display_rotation" in _call(["ffmpeg", "-hide_banner", "-h", "full"]).stdout


def _rotation_options(rotation: float) -> tuple[list[str], list[str]]:
    if not rotation:
        return [], []
    if _has_display_rotation():
        return ["-display_rotation:v:0", str(rotation)], []
    # FFmpeg 5 (Debian Bookworm) writes the MP4 display matrix on a stream copy.
    return [], ["-metadata:s:v:0", f"rotate={rotation:g}"]


def _anchor(parent: Path, n: int, destination: Path) -> Path:
    _ff(
        [
            *MEDIA_INPUT,
            "-i",
            parent,
            "-map",
            "0:v:0",
            "-vf",
            f"select='eq(n,{n})'",
            "-frames:v",
            "1",
            destination,
        ]
    )
    return destination


def _active_times(times: list[Fraction], ranges: list, clock: str) -> str:
    # A two-input filter can have a different frame counter from its primary input
    # when the retake starts later. Use the source's actual presentation times.
    # Midpoints keep both ends inclusive, including across irregular frame intervals.
    windows = []
    for lo, hi in ranges:
        left = (times[lo - 1] + times[lo]) / 2
        right = (times[hi] + times[hi + 1]) / 2
        windows.append(f"gte({clock},{left})*lt({clock},{right})")
    return "+".join(windows)


def _flash_graph(frames: list[int], times: list[Fraction]) -> str:
    # A three-picture ring excludes the middle (flashed) frame. Shift each
    # replacement back to that middle frame's actual PTS, including on VFR takes.
    active = _active_times(times, [(n, n) for n in frames], "t")
    return (
        "[0:v:0]split[base][adjacent];"
        "[adjacent]tmix=frames=3:weights='1 0 1',"
        "setpts='if(eq(N,0),PTS,PREV_INPTS)',trim=start_frame=1[patches];"
        f"[base][patches]blend=all_expr=B:enable='{active}'[picture]"
    )


_DIRECTION = {
    "freeze": "Continue the intended physical movement through this interval.",
    "anatomy": "Keep each limb connected and each visible digit individually traceable as it moves.",
    "contact": "Show solid surfaces meeting, a secure grip and a continuous change of support.",
    "object_continuity": "Carry the same solid object through the motion with consistent shape and surface.",
    "motion": "Connect the poses with a physically continuous trajectory.",
    "scene_continuity": "Maintain the set, lighting and camera geometry throughout the shot.",
    "action": "Show the requested action and its consequence in the same take.",
    "luminance_flash": "Hold the established exposure through this interval.",
    "contrast_rebound": "Match the existing shadows and highlights across both ends of the repair.",
    "temporal_jump": "Follow the existing positions and direction of movement through both ends of the repair.",
}


def _repair_prompt(
    prompt: str,
    findings: list[dict],
    times: list[Fraction],
    origin: Fraction,
    time_scale: float = 1,
) -> str:
    directions = []
    for finding in sorted(
        findings, key=lambda f: {"critical": 0, "major": 1}.get(f.get("severity"), 2)
    ):
        start, end = finding["start_frame"], finding["end_frame"]
        direction = _DIRECTION.get(
            finding["category"], "Correct the observed discontinuity."
        )
        description = str(finding["description"]).strip()[:500]
        directions.append(
            f"At {float(times[start] - origin) * time_scale:.3f}–{float(times[end] - origin) * time_scale:.3f} s, "
            f"the preceding take showed: {description} {direction}"
        )
    notes = "\n".join(directions)[:8000]
    header = "Retake the following shot. Preserve its subjects, framing, setting and timing.\n"
    suffix = "\nObserved faults and retake direction:\n" + notes
    return header + prompt[: 16000 - len(header) - len(suffix)] + suffix


def _identity_anchors(findings: list[dict], count: int, both: bool) -> list[int]:
    # Temporal order matters. A clean final grip is a poor opening image for a reach.
    # For each half choose the least affected pose, then the closest pose to its endpoint.
    risk = [(0, 0) for _ in range(count)]
    for issue in findings:
        weight = {"minor": 1, "major": 2, "critical": 3}[issue["severity"]]
        for frame in range(issue["start_frame"], issue["end_frame"] + 1):
            worst, total = risk[frame]
            risk[frame] = (max(worst, weight), total + weight)
    if not both:
        return [min(range(count), key=risk.__getitem__)]
    middle = (count + 1) // 2
    return [
        min(range(middle), key=risk.__getitem__),
        min(range(count - 1, middle - 1, -1), key=risk.__getitem__),
    ]


def _repair_window(findings: list[dict]) -> tuple[int, int, list[dict]]:
    """Choose one continuous action interval per generated patch."""
    windows = []
    for issue in sorted(findings, key=lambda f: f["start_frame"]):
        first, last = issue["start_frame"], issue["end_frame"]
        if windows and first <= windows[-1][1] + 1:
            windows[-1][1] = max(windows[-1][1], last)
            windows[-1][2].append(issue)
        else:
            windows.append([first, last, [issue]])

    def priority(window):
        first, last, issues = window
        return (
            any(f.get("origin") == "editor" for f in issues),
            max(
                {"minor": 1, "major": 2, "critical": 3}.get(f.get("severity"), 0)
                for f in issues
            ),
            last - first + 1,
        )

    first, last, issues = max(windows, key=priority)
    return first, last, issues


def generate_candidate(
    output: Path,
    *,
    prompt: str,
    aspect: str,
    duration: float,
    seed: int,
    reference: Path | None = None,
    end_reference: Path | None = None,
    corrected_opening: Path | None = None,
    parent: Path | None = None,
    findings: list[dict] | None = None,
    language: str = "en",
) -> dict:
    """Generate an opening take or repair a reviewed one, retaining audio on every repair."""
    output = Path(output)
    generation = dict(language=language, aspect=aspect, duration=duration, seed=seed)
    if parent is None:
        if corrected_opening is not None:
            raise ValueError("A corrected opening needs a parent take.")
        return dict(
            generate_local(
                "video",
                prompt,
                output,
                reference=reference,
                end_reference=end_reference,
                **generation,
            ),
            uses_model=True,
        )

    parent = Path(parent).resolve(strict=True)
    if parent == output.resolve() or output.suffix.lower() != ".mp4":
        raise ValueError("A repair needs a separate MP4 destination.")
    if not findings and corrected_opening is None:
        raise ValueError("A repair requires findings from the parent take.")
    findings = findings or []
    if corrected_opening is not None:
        corrected_opening = Path(corrected_opening).resolve(strict=True)
    source = _picture(parent)
    times = source["times"]
    rotation = source["rotation"]
    count = len(times)
    for finding in findings:
        lo, hi = finding["start_frame"], finding["end_frame"]
        if type(lo) is not int or type(hi) is not int or not 0 <= lo <= hi < count:
            raise ValueError("A repair finding is outside the parent frame range.")

    flashes = sorted({f["start_frame"] for f in findings})
    isolated_flashes = (
        corrected_opening is None
        and all(
            f["category"] == "luminance_flash"
            and f["start_frame"] == f["end_frame"]
            and 0 < f["start_frame"] < count - 1
            for f in findings
        )
        and all(b > a + 1 for a, b in zip(flashes, flashes[1:]))
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        scratch = Path(work)
        candidate = scratch / "candidate.mp4"
        inputs = ["-copyts", "-noautorotate", *MEDIA_INPUT, "-i", parent]
        if isolated_flashes:
            graph = _flash_graph(flashes, times)
            details = dict(
                uses_model=False,
                model="FFmpeg",
                revision="neighbor-average-v1",
                method="replace_isolated_flash",
                repaired_frames=flashes,
            )
        else:
            if corrected_opening is None:
                first, last, window_findings = _repair_window(findings)
            else:
                first, last, window_findings = 0, count - 1, findings
            metal = bool(os.getenv("STUDIO_WAN_METAL_DIR"))
            interior = 0 < first and last < count - 1 and metal
            if interior:
                # Take poses immediately outside this window. A performance generated
                # between distant endpoints has a different trajectory at intervening
                # frames and cannot supply isolated islands from the parent's action.
                begin, end = first - 1, last + 1
                anchors = [begin, end]
            else:
                begin, end = 0, count - 1
                # Wan fixes the final latent when given an end pose. A new
                # opening can produce a different performance, which then
                # dissolves into the old ending under that constraint.
                anchors = (
                    _identity_anchors(findings, count, metal and count > 1)
                    if corrected_opening is None
                    else []
                )
            reference = corrected_opening or _anchor(
                parent, anchors[0], scratch / "opening.png"
            )
            end_reference = (
                _anchor(parent, anchors[1], scratch / "ending.png")
                if len(anchors) > 1
                else None
            )
            replacement = scratch / "motion.mp4"
            end_time = (
                times[end + 1] if end + 1 < count else times[0] + source["duration"]
            )
            source_duration = float(end_time - times[begin])
            generation["duration"] = source_duration
            if metal:
                # Request a native pose per source frame when the 16 fps worker's
                # 15-second compute limit allows, then restore the source clock.
                generation["duration"] = max(
                    source_duration, min((end - begin + 1) / 16, 15)
                )
            instruction = _repair_prompt(
                prompt,
                window_findings if interior else findings,
                times,
                times[begin],
                time_scale=generation["duration"] / source_duration,
            )
            model = generate_local(
                "video",
                instruction,
                replacement,
                reference=reference,
                end_reference=end_reference,
                **generation,
            )
            picture = _picture(replacement)
            # Fit the generated duration to the reviewed take. The primary video drives
            # this blend, so every output frame retains its original presentation time.
            native_span = picture["times"][-1] - picture["times"][0]
            scale = (times[end] - times[begin]) / native_span if native_span else 1
            ranges = [[first, last]] if interior else [[0, count - 1]]
            # T is the primary output frame's PTS inside blend. On older FFmpeg the
            # generic enable=t can instead be evaluated at an intermediate secondary
            # event during an irregular frame interval.
            mix = f"if({_active_times(times, ranges, 'T')},B,A)" if interior else "B"
            # Anchors are displayed upright. Return generated pixels to the parent's
            # coded orientation before blending, then restore its display transform on mux.
            orient = {
                0: "",
                90: "transpose=clock,",
                180: "hflip,vflip,",
                270: "transpose=cclock,",
            }.get(rotation, f"rotate={rotation}*PI/180,")
            graph = (
                f"[1:v:0]{orient}scale={source['width']}:{source['height']},format={source['pix_fmt']},"
                f"settb={source['time_base']},setpts=(PTS-STARTPTS)*{scale}+{times[begin]}/TB[retake];"
                f"[0:v:0][retake]blend=all_expr='{mix}'[picture]"
            )
            inputs += [*MEDIA_INPUT, "-i", replacement]
            details = dict(
                model,
                uses_model=True,
                method="anchored_interval_retake" if interior else "conditioned_retake",
                repair_prompt=instruction,
                generated_sha256=_hash(replacement),
                generated_size=[picture["width"], picture["height"]],
                generated_duration_seconds=float(picture["duration"]),
                generated_fps=float(len(picture["times"]) / picture["duration"]),
                applied_frame_ranges=ranges,
                source_anchor_frames=anchors,
                retake_interval=[begin, end],
            )
            if corrected_opening is not None:
                details.update(
                    method="corrected_opening_retake",
                    corrected_opening_sha256=_hash(corrected_opening),
                )

        # Encode the decoded parent format losslessly, then remux untouched audio.
        # Carry audio in a separate copy pass so a video frame limit cannot truncate it.
        picture_file = scratch / "picture.mp4"
        _ff(
            [
                *inputs,
                "-filter_complex",
                graph,
                "-map",
                "[picture]",
                "-an",
                "-frames:v",
                str(count),
                "-fps_mode:v",
                "passthrough",
                "-enc_time_base:v",
                source["time_base"],
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-qp",
                "0",
                "-pix_fmt",
                source["pix_fmt"],
                "-avoid_negative_ts",
                "disabled",
                picture_file,
            ]
        )
        rotation_input, rotation_output = _rotation_options(rotation)
        _ff(
            [
                "-copyts",
                *rotation_input,
                "-i",
                picture_file,
                *MEDIA_INPUT,
                "-i",
                parent,
                "-map",
                "0:v:0",
                "-map",
                "1:a?",
                "-map_metadata",
                "1",
                "-c",
                "copy",
                "-avoid_negative_ts",
                "disabled",
                "-movflags",
                "+faststart",
                *rotation_output,
                candidate,
            ]
        )
        repaired = _picture(candidate)
        for key in ("width", "height", "times", "duration", "rotation"):
            if repaired[key] != source[key]:
                raise ValueError(f"The proposed repair changed parent video {key}.")
        result = dict(
            details,
            kind="video",
            provider="local",
            parent_sha256=_hash(parent),
            sha256=_hash(candidate),
            file=output.name,
            frames=count,
            width=source["width"],
            height=source["height"],
            fps=float(count / source["duration"]),
            duration_seconds=float(source["duration"]),
            audio="copied_from_parent",
        )
        candidate.replace(output)
    return result
