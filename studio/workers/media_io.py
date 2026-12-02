"""Shared media probes, source lookup, and frame-accurate subtitle timing."""

import hashlib
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

MEDIA_INPUT = [
    "-protocol_whitelist",
    "file,pipe",
    "-format_whitelist",
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,wav,mp3,ogg,flac,aiff,aac,avi,mxf,mpeg,mpegts",
]


def _call(command, *, stdin=None, timeout=3600):
    try:
        run = subprocess.run(
            list(map(str, command)),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Render dependency missing: {command[0]}") from exc
    if run.returncode:
        raise ValueError(f"{Path(command[0]).name} failed: {run.stderr[-1400:]}")
    return run


def _ff(args, *, measure=False):
    return _call(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "info" if measure else "error",
            "-y",
            *args,
        ]
    )


def _probe(path):
    return json.loads(
        _call(
            [
                "ffprobe",
                "-v",
                "error",
                *MEDIA_INPUT,
                "-show_entries",
                "format=duration:stream=codec_type,codec_name,width,height,sample_rate,channels,r_frame_rate,pix_fmt,nb_frames,color_space,color_range,color_primaries,color_transfer",
                "-of",
                "json",
                path,
            ]
        ).stdout
    )


def _local(value, lang):
    return str(value.get(lang) or "") if isinstance(value, dict) else str(value or "")


def _source(paths, asset_id):
    if asset_id not in paths or not Path(paths[asset_id]).is_file():
        raise ValueError(f"Selected asset is unavailable: {asset_id}")
    return Path(paths[asset_id]).resolve()


def _frames(shots, fps):
    if not shots:
        raise ValueError("Add at least one shot before rendering")
    elapsed = 0.0
    start = 0
    result = []
    for shot in shots:
        seconds = float(shot["duration"])
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Each shot needs a positive duration")
        elapsed += seconds
        end = round(elapsed * fps)
        if end <= start:
            raise ValueError("A shot is shorter than one frame at this delivery rate")
        result.append((start, end - start))
        start = end
    if elapsed > 7200.01:
        raise ValueError("Maximum production length is 120 minutes")
    return result


def _stamp(seconds, separator):
    millis = round(seconds * 1000)
    hours, tail = divmod(millis, 3600000)
    minutes, tail = divmod(tail, 60000)
    secs, ms = divmod(tail, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{separator}{ms:03d}"


def _captions(shots, positions, fps, language, folder):
    cues = [
        (start / fps, (start + frames) / fps, _local(s.get("voiceover"), language))
        for s, (start, frames) in zip(shots, positions)
    ]
    for suffix, sep in [("srt", ","), ("vtt", ".")]:
        data = ["WEBVTT\n"] if suffix == "vtt" else []
        for i, (start, end, value) in enumerate((c for c in cues if c[2]), 1):
            data.append(f"{i}\n{_stamp(start, sep)} --> {_stamp(end, sep)}\n{value}\n")
        (folder / f"captions.{language}.{suffix}").write_text(
            "\n".join(data) + "\n", encoding="utf-8"
        )


def _voice(text, lang, path):
    exe = shutil.which("espeak-ng")
    if exe:
        _call([exe, "-v", lang, "-w", path, "--stdin"], stdin=text)
    else:
        _call(
            [
                sys.executable,
                Path(__file__).with_name("speech.py"),
                lang,
                path,
            ],
            stdin=text,
        )


def _hash(path):
    with path.open("rb") as reader:
        return hashlib.file_digest(reader, "sha256").hexdigest()
