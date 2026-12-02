"""Evaluate a named recipient specification against the actual encoded deliverables."""

import json
import math
import re
from fractions import Fraction
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RecipientProfile(BaseModel):
    model_config = ConfigDict(
        extra="forbid", allow_inf_nan=False, str_strip_whitespace=True
    )
    recipient: str = Field(min_length=1, max_length=160)
    specification: str = Field(min_length=1, max_length=800)
    width: int = Field(ge=1, le=16384)
    height: int = Field(ge=1, le=16384)
    fps: str = Field(max_length=30)
    codec: str = Field(pattern=r"^[a-z0-9_]{1,30}$")
    duration_seconds: float | None = Field(default=None, gt=0, le=7200)
    duration_tolerance_frames: float = Field(default=1, ge=0, le=12)
    loudness_lufs: float = Field(ge=-70, le=0)
    loudness_tolerance_lu: float = Field(ge=0, le=10)
    maximum_true_peak_dbtp: float = Field(ge=-60, le=0)
    allow_silence: bool = False
    captions: list[Literal["srt", "vtt"]] = Field(default_factory=list, max_length=2)
    manual_requirements: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("fps", mode="before")
    @classmethod
    def frame_rate(cls, value):
        text = str(value).strip()
        if not re.fullmatch(r"\d{1,6}(?:[./]\d{1,6})?", text):
            raise ValueError("Enter an exact frame rate such as 25 or 24000/1001")
        try:
            rate = Fraction(text)
        except (ValueError, ZeroDivisionError) as exc:
            raise ValueError("Invalid recipient frame rate") from exc
        if not 1 <= rate <= 240:
            raise ValueError("Recipient frame rate must be between 1 and 240")
        return str(rate)

    @field_validator("manual_requirements")
    @classmethod
    def manual_items(cls, values):
        if any(not x.strip() or len(x) > 800 for x in values):
            raise ValueError(
                "Enter one non-empty manual requirement per line, up to 800 characters"
            )
        return list(dict.fromkeys(x.strip() for x in values))

    @field_validator("captions")
    @classmethod
    def unique_captions(cls, values):
        return list(dict.fromkeys(values))


def validate_delivery(delivery: dict) -> dict:
    """Preserve other per-aspect settings while validating named profiles."""
    for aspect, values in delivery.items():
        if aspect not in {"16:9", "9:16"} or not isinstance(values, dict):
            raise ValueError("Invalid delivery aspect or settings")
        if "recipient_profile" in values and values["recipient_profile"] is not None:
            RecipientProfile.model_validate(values["recipient_profile"])
    return delivery


def _profile(document, aspect):
    raw = (document.get("delivery") or {}).get(aspect, {}).get("recipient_profile")
    return RecipientProfile.model_validate(raw) if raw is not None else None


def recipient_settings(doc, aspect, mode):
    """Apply the declared targets the installed renderer can encode."""
    profile = _profile(doc, aspect)
    if not profile or mode != "master":
        return {}
    settings = {}
    fps = Fraction(profile.fps)
    if fps in (24, 25, 30):
        settings["fps"] = int(fps)
    if profile.codec in {"h264", "prores"}:
        settings["codec"] = profile.codec
    if -40 <= profile.loudness_lufs <= -5:
        settings["target_lufs"] = profile.loudness_lufs
    if -9 <= profile.maximum_true_peak_dbtp <= 0:
        settings["true_peak"] = profile.maximum_true_peak_dbtp
    return settings


def _number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _caption_check(path, kind, duration, tolerance):
    if not path or not path.is_file():
        return False, "Missing sidecar"
    try:
        text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
    except (OSError, UnicodeError):
        return False, "Unreadable UTF-8 sidecar"
    if kind == "vtt" and (
        not text.splitlines() or text.splitlines()[0].strip() != "WEBVTT"
    ):
        return False, "Missing WEBVTT header"
    separator = "," if kind == "srt" else r"\."
    stamp = rf"(\d{{2,}}):([0-5]\d):([0-5]\d){separator}(\d{{3}})"
    clock = re.compile(rf"^{stamp}\s+-->\s+{stamp}$")
    count = 0
    for block in re.split(r"\n\s*\n", text):
        lines = block.splitlines()
        if kind == "vtt" and lines == ["WEBVTT"]:
            continue
        if lines and lines[0].isdigit():
            lines = lines[1:]
        if len(lines) < 2:
            return False, "Missing timed cue or cue text"
        match = clock.fullmatch(lines[0].strip())
        if not match or not " ".join(lines[1:]).strip():
            return False, "Malformed cue or empty text"
        parts = tuple(map(int, match.groups()))
        times = [
            h * 3600 + m * 60 + s + ms / 1000 for h, m, s, ms in (parts[:4], parts[4:])
        ]
        if not 0 <= times[0] < times[1] or times[1] > duration + tolerance + 0.0005:
            return False, "Cue falls outside the programme"
        count += 1
    return count > 0, f"{count} timed cues"


def _safe_file(folder, name):
    if not isinstance(name, str) or not name or Path(name).name != name:
        return None
    path = (folder / name).resolve()
    return path if path.parent == folder.resolve() else None


def write_report(
    doc, out: Path, result: dict, language: str, aspect: str, mode: str
) -> dict:
    """Use measurements of the finished encoded file recorded by studio.media."""
    out = Path(out)
    manifest_path = _safe_file(out, result.get("manifest"))
    if not manifest_path:
        raise ValueError("Missing final render measurement manifest")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    probe = manifest.get("probe") or {}
    streams = probe.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = any(s.get("codec_type") == "audio" for s in streams)
    try:
        fps = Fraction(str(video.get("r_frame_rate")))
        frames = int(video.get("nb_frames"))
        picture_duration = float(frames / fps) if fps > 0 and frames > 0 else None
    except (TypeError, ValueError, ZeroDivisionError):
        fps, picture_duration = None, None
    container_duration = _number(probe.get("format", {}).get("duration"))
    raw_lufs, raw_peak = (
        manifest.get("measured_lufs"),
        manifest.get("measured_true_peak_dbtp"),
    )
    lufs, peak = _number(raw_lufs), _number(raw_peak)
    silent = (
        audio
        and str(raw_lufs).strip().lower() == str(raw_peak).strip().lower() == "-inf"
    )
    actual = {
        "width": video.get("width"),
        "height": video.get("height"),
        "fps": str(fps) if fps else None,
        "codec": video.get("codec_name"),
        "audio_stream": audio,
        "digital_silence": silent,
        "duration_seconds": container_duration,
        "picture_seconds": picture_duration,
        "integrated_lufs": lufs,
        "true_peak_dbtp": peak,
    }
    checks = []
    profile = _profile(doc, aspect)

    def check(name, expected, measured, passed):
        checks.append(
            {
                "name": name,
                "expected": expected,
                "measured": measured,
                "status": "passed" if passed else "failed",
            }
        )

    if profile:
        required_rate = Fraction(profile.fps)
        check("frame_rate", str(required_rate), actual["fps"], fps == required_rate)
        check(
            "dimensions",
            [profile.width, profile.height],
            [actual["width"], actual["height"]],
            (actual["width"], actual["height"]) == (profile.width, profile.height),
        )
        check(
            "picture_codec",
            profile.codec,
            actual["codec"],
            actual["codec"] == profile.codec,
        )
        target_duration = profile.duration_seconds or doc["duration"]
        tolerance = profile.duration_tolerance_frames / float(required_rate)
        for name, value in (
            ("container_duration", container_duration),
            ("picture_duration", picture_duration),
        ):
            check(
                name,
                {
                    "seconds": target_duration,
                    "tolerance_frames": profile.duration_tolerance_frames,
                },
                value,
                value is not None and abs(value - target_duration) <= tolerance + 1e-7,
            )
        check("audio_stream", True, audio, audio)
        silent_allowed = silent and profile.allow_silence
        check(
            "integrated_loudness",
            {
                "lufs": profile.loudness_lufs,
                "tolerance_lu": profile.loudness_tolerance_lu,
                "allow_silence": profile.allow_silence,
            },
            "digital_silence" if silent else lufs,
            silent_allowed
            or (
                audio
                and lufs is not None
                and abs(lufs - profile.loudness_lufs)
                <= profile.loudness_tolerance_lu + 1e-7
            ),
        )
        check(
            "true_peak",
            {
                "maximum_dbtp": profile.maximum_true_peak_dbtp,
                "allow_silence": profile.allow_silence,
            },
            "digital_silence" if silent else peak,
            silent_allowed
            or (
                audio
                and peak is not None
                and peak <= profile.maximum_true_peak_dbtp + 1e-7
            ),
        )
        for suffix in profile.captions:
            name = result.get("caption" if suffix == "srt" else suffix)
            file = (
                _safe_file(out, name)
                if name and name.endswith(f".{language}.{suffix}")
                else None
            )
            valid, detail = _caption_check(
                file, suffix, picture_duration or 0, tolerance
            )
            check(
                f"captions_{suffix}",
                f"Timed {language} {suffix.upper()} sidecar",
                detail,
                valid,
            )
    failures = [x["name"] for x in checks if x["status"] == "failed"]
    manual = profile.manual_requirements if profile else []
    measured = "unconfigured" if not profile else "failed" if failures else "passed"
    status = measured
    if profile and mode == "preview":
        status = "preview_only"
    elif measured == "passed" and manual:
        status = "manual_pending"
    report = {
        "schema_version": 1,
        "filename": "recipient-qc.json",
        "status": status,
        "measured_status": measured,
        "project_id": doc.get("id"),
        "project_version": doc.get("version"),
        "language": language,
        "aspect": aspect,
        "mode": mode,
        "video_sha256": manifest.get("sha256", {}).get(result.get("video")),
        "source": "FFprobe on encoded video, FFmpeg loudnorm input analysis on its decoded audio, and caption sidecars",
        "recipient_profile": profile.model_dump() if profile else None,
        "measurements": actual,
        "checks": checks,
        "failures": failures,
        "manual_review": [
            {"requirement": item, "status": "pending"} for item in manual
        ],
        "recipient_acceptance": "unverified",
    }
    (out / report["filename"]).write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False),
        encoding="utf-8",
    )
    return report
