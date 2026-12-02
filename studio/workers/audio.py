"""Bounded multitrack rendering and EBU loudness measurements."""

import json
import math
import re
import tempfile
from collections import defaultdict
from pathlib import Path

from .media_io import MEDIA_INPUT, _ff, _probe, _source


def _audio_chunk(clips, total, target):
    """Mix independent, time-positioned inputs. All delivered stems start at zero."""
    args = ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={total:.8f}"]
    filters = ["[0:a]anull[silence]"]
    labels = ["[silence]"]
    for index, clip in enumerate(clips, 1):
        if clip.get("source_start"):
            args.extend(["-ss", f"{clip['source_start']:.8f}"])
        args.extend([*MEDIA_INPUT, "-i", clip["path"]])
        speed = clip.get("speed", 1)
        chain = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
        if speed != 1:
            chain += f"atempo={speed:.7f},"
        chain += f"atrim=duration={clip['duration']:.7f},asetpts=PTS-STARTPTS,volume={clip['gain']:.5f},"
        chain += f"adelay={round(clip['start'] * 48000)}S:all=1"
        filters.append(f"[{index}:a:0]{chain}[a{index}]")
        labels.append(f"[a{index}]")
    filters.append(
        "".join(labels) + f"amix=inputs={len(labels)}:duration=first:normalize=0[out]"
    )
    _ff(
        [
            *args,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[out]",
            "-ar",
            48000,
            "-ac",
            2,
            "-c:a",
            "pcm_f32le",
            target,
        ]
    )


def _audio_track(clips, total, target):
    # Bound decoder fan-out and delay buffers for long-form projects.
    if total <= 60 or not clips:
        _audio_chunk(clips, total, target)
        return
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        work = Path(tmp)
        cuts = []
        for n in range(math.ceil(total / 60)):
            start = n * 60
            end = min(total, start + 60)
            section = []
            for c in clips:
                left = max(c["start"], start)
                right = min(c["start"] + c["duration"], end)
                if right > left:
                    section.append(
                        {
                            **c,
                            "start": left - start,
                            "duration": right - left,
                            "source_start": c.get("source_start", 0)
                            + (left - c["start"]) * c.get("speed", 1),
                        }
                    )
            name = f"part-{n:05d}.wav"
            _audio_chunk(section, end - start, work / name)
            cuts.append(f"file '{name}'\n")
        (work / "parts.txt").write_text("".join(cuts))
        _ff(
            [
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                work / "parts.txt",
                "-c:a",
                "copy",
                target,
            ]
        )


def _timeline_audio(project, paths, lang, total):
    tracks = defaultdict(list)
    for track in (project.get("timeline") or {}).get("tracks", []):
        for clip in track["clips"]:
            if clip.get("language") and clip["language"] != lang:
                continue
            path = _source(paths, clip["asset_id"])
            start = float(clip.get("start", 0))
            if start >= total:
                continue
            available = float(_probe(path)["format"]["duration"])
            length = min(
                float(clip.get("duration") or available), available, total - start
            )
            if length > 0:
                tracks[track["kind"]].append(
                    {
                        "path": path,
                        "asset_id": clip["asset_id"],
                        "start": start,
                        "duration": length,
                        "gain": float(clip.get("gain", 1)),
                    }
                )
    return tracks


def _measure(path, target_lufs, true_peak):
    effect = f"loudnorm=I={target_lufs}:TP={true_peak}:LRA=11"
    run = _ff(
        ["-i", path, "-af", effect + ":print_format=json", "-f", "null", "-"],
        measure=True,
    )
    found = re.findall(r'\{[^{}]*"input_i"[^{}]*\}', run.stderr)
    return effect, json.loads(found[-1])


def audio_excerpt(source, destination, start, end):
    """Write a sample-bounded, click-free PCM excerpt without changing its source."""
    info = _probe(source)
    stream = next(
        (row for row in info["streams"] if row["codec_type"] == "audio"), None
    )
    if not stream:
        raise ValueError("Select a source with an audio stream")
    rate = int(stream["sample_rate"])
    if not 0 <= start < end <= float(info["format"]["duration"]) + 1 / rate:
        raise ValueError("The excerpt must start and end within the source audio")
    first, stop = round(start * rate), round(end * rate)
    if stop - first < 3:
        raise ValueError(
            "Choose an end after the start, with at least three audio samples"
        )
    # Compressed containers can report encoder padding in their duration. Measure
    # the decoded selection so the final fade always ends on its last real sample.
    trimmed = destination.with_name("decoded.wav")
    _ff(
        [
            *MEDIA_INPUT,
            "-i",
            source,
            "-map",
            "0:a:0",
            "-af",
            f"atrim=start_sample={first}:end_sample={stop},asetpts=PTS-STARTPTS",
            "-map_metadata",
            "-1",
            "-c:a",
            "pcm_f32le",
            "-rf64",
            "auto",
            trimmed,
        ]
    )
    duration = _probe(trimmed).get("format", {}).get("duration")
    frames = round(float(duration or 0) * rate)
    if frames < 3:
        raise ValueError("The excerpt contains too few decoded audio samples")
    fade = min(max(1, round(rate * 0.01)), (frames - 1) // 2)
    _ff(
        [
            *MEDIA_INPUT,
            "-i",
            trimmed,
            "-map",
            "0:a:0",
            "-af",
            f"afade=t=in:ss=0:ns={fade},afade=t=out:ss={frames - 1 - fade}:ns={fade}",
            "-map_metadata",
            "-1",
            "-c:a",
            "pcm_s24le",
            "-rf64",
            "auto",
            destination,
        ]
    )
    return {
        "start_seconds": first / rate,
        "end_seconds": (first + frames) / rate,
        "fade_seconds": fade / rate,
        "duration_seconds": frames / rate,
        "sample_rate": rate,
        "channels": int(stream["channels"]),
        "format": "pcm_s24le",
    }
