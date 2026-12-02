"""Editable OpenTimelineIO and Fountain project bundles."""

import json
import mimetypes
import os
import re
import shutil
import tempfile
import zipfile
from itertools import product
from pathlib import Path

from ..domain import picture_for, still_camera
from .audio import _timeline_audio
from .boards import board, titles
from .media_io import _captions, _ff, _frames, _hash, _local, _probe, _source, _voice


def export_bundle(project, asset_paths, output_path: Path, *, aspect="16:9"):
    """Export independently relinkable, bilingual OTIO cuts and their original source media."""
    from urllib.parse import quote

    import opentimelineio as otio

    output_path = Path(output_path).resolve()
    dimensions = {"16:9": (1920, 1080), "9:16": (1080, 1920)}
    if aspect not in dimensions:
        raise ValueError("Choose 16:9 or 9:16 as the primary editing format")
    primary_aspect = aspect
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fps = 24
    shots = project["shots"]
    positions = _frames(shots, fps) if shots else []
    rt = otio.opentime.RationalTime
    tr = otio.opentime.TimeRange

    def time_range(frames):
        return tr(rt(0, fps), rt(frames, fps))

    def clip(name, filename, frames):
        return otio.schema.Clip(
            name=name,
            source_range=time_range(frames),
            media_reference=otio.schema.ExternalReference(
                target_url=quote(filename, safe="/._-")
            ),
        )

    with tempfile.TemporaryDirectory(dir=output_path.parent) as tmp:
        work = Path(tmp)
        (work / "editorial").mkdir()
        # Generated archive names are portable even if two originals have the same name.
        stored = {}
        media_rows = []
        for i, asset in enumerate(project.get("assets", [])):
            src = _source(asset_paths, asset["id"])
            suffix = Path(asset.get("name", "")).suffix.lower()
            if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
                mime = asset.get("media_type") or "application/octet-stream"
                suffix = (
                    ".wav"
                    if mime == "audio/wav"
                    else mimetypes.guess_extension(mime) or ".bin"
                )
            filename = f"assets/{i + 1:05d}{suffix}"
            stored[asset["id"]] = filename
            media_rows.append((src, filename))
        picture_refs = {
            picture_for(shot, frame) or shot.get("keyframe_id")
            for shot, frame in product(shots, dimensions)
        }
        video_sources = {
            a["id"]: _probe(_source(asset_paths, a["id"]))
            for a in project.get("assets", [])
            if a.get("media_type", "").startswith("video/") and a["id"] in picture_refs
        }
        languages = project.get("languages") or ["en"]
        original_document = json.loads(json.dumps(project))
        for row in original_document.get("assets", []):
            row["url"] = stored[row["id"]]
        (work / "project.json").write_text(
            json.dumps(original_document, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        screenplay = project.get("script", "")
        if not screenplay.lstrip().lower().startswith("title:"):
            title = " ".join(project.get("title", "Untitled").splitlines())
            screenplay = f"Title: {title}\n\n{screenplay}"
        (work / "screenplay.fountain").write_text(
            screenplay.rstrip() + "\n", encoding="utf-8"
        )
        board_files = {}
        for (i, s), frame in product(enumerate(shots), dimensions):
            if not (picture_for(s, frame) or s.get("keyframe_id")):
                prefix = "board" if frame == "16:9" else "board-9x16"
                filename = f"editorial/{prefix}-{i + 1:04d}.png"
                board(
                    project, s, i, (1280, 720) if frame == "16:9" else (720, 1280)
                ).save(work / filename)
                board_files[frame, i] = filename
        for language, frame in product(languages, dimensions):
            slug = frame.replace(":", "x")
            timeline = otio.schema.Timeline(
                name=f"{project.get('title', 'Untitled')} ({language}, {frame})"
            )
            timeline.metadata["studio"] = {
                "language": language,
                "aspect": frame,
                "project_version": project.get("version"),
            }
            video = otio.schema.Track(name="Picture", kind=otio.schema.TrackKind.Video)
            overlays = otio.schema.Track(
                name="Approved screen copy", kind=otio.schema.TrackKind.Video
            )
            voice = otio.schema.Track(
                name="Guide and recorded voices", kind=otio.schema.TrackKind.Audio
            )
            native_audio = otio.schema.Track(
                name="Native picture audio", kind=otio.schema.TrackKind.Audio
            )
            total = sum(n for _, n in positions) / fps
            imported_tracks = _timeline_audio(project, asset_paths, language, total)
            for i, (s, (start, frames)) in enumerate(zip(shots, positions)):
                ref = picture_for(s, frame) or s.get("keyframe_id")
                source_name = stored[ref] if ref else board_files[frame, i]
                source_info = video_sources.get(ref)
                source_in = round(s.get("source_start", 0) * fps) if source_info else 0
                use_frames = frames
                if source_info:
                    available_frames = round(
                        float(source_info["format"]["duration"]) * fps
                    )
                    if source_in >= available_frames:
                        raise ValueError("Trim starts beyond the source video")
                    use_frames = min(
                        frames,
                        available_frames - source_in,
                    )
                item = clip(s["title"], source_name, use_frames)
                item.source_range = tr(rt(source_in, fps), rt(use_frames, fps))
                item.metadata["studio"] = {
                    "shot_id": s["id"],
                    "asset_id": ref,
                    "aspect": frame,
                    "start_frame": start,
                    "frames": frames,
                    **still_camera(s, bool(ref) and not source_info, frames),
                    "aspect_assets": s.get("aspect_assets") or {},
                    "shared_asset_id": s.get("asset_id"),
                    "description": s.get("description", ""),
                    "composition": s.get("composition", {}),
                    "approved": bool(s.get("approved")),
                }
                video.append(item)
                if use_frames < frames:
                    hold = clip(
                        s["title"] + " — hold", source_name, frames - use_frames
                    )
                    hold.source_range = tr(
                        rt(source_in + use_frames - 1, fps),
                        rt(frames - use_frames, fps),
                    )
                    hold.metadata["studio"] = {"hold_of": s["id"]}
                    hold.effects.append(otio.schema.FreezeFrame())
                    video.append(hold)
                if source_info and any(
                    r["codec_type"] == "audio" for r in source_info["streams"]
                ):
                    audio_item = clip(s["title"], source_name, use_frames)
                    audio_item.source_range = tr(
                        rt(source_in, fps), rt(use_frames, fps)
                    )
                    native_audio.append(audio_item)
                    if use_frames < frames:
                        native_audio.append(
                            otio.schema.Gap(
                                source_range=time_range(frames - use_frames)
                            )
                        )
                else:
                    native_audio.append(
                        otio.schema.Gap(source_range=time_range(frames))
                    )
                copy = _local(s.get("overlay"), language)
                if copy:
                    filename = f"editorial/overlay-{language}-{slug}-{i:04d}.png"
                    titles(dimensions[frame], copy).save(work / filename)
                    overlays.append(clip(copy, filename, frames))
                else:
                    overlays.append(otio.schema.Gap(source_range=time_range(frames)))
                ref = _local(s.get("voice_asset_id"), language)
                spoken = _local(s.get("voiceover"), language)
                occupied = any(
                    c["start"] <= (start + 0.5) / fps
                    and c["start"] + c["duration"] >= (start + frames - 0.5) / fps
                    and c["gain"] > 0
                    for c in imported_tracks["voice"]
                )
                if (ref or spoken) and not occupied:
                    if ref:
                        filename = stored[ref]
                        available = float(
                            _probe(_source(asset_paths, ref))["format"]["duration"]
                        )
                    else:
                        filename = f"editorial/guide-{language}-{i:04d}.wav"
                        if not (work / filename).is_file():
                            _voice(spoken, language, work / filename)
                            seconds = float(
                                _probe(work / filename)["format"]["duration"]
                            )
                            if seconds > frames / fps:
                                tempo = seconds / (frames / fps)
                                replacement = work / "shortened.wav"
                                _ff(
                                    [
                                        "-i",
                                        work / filename,
                                        "-af",
                                        f"atempo={tempo:.7f}",
                                        replacement,
                                    ]
                                )
                                replacement.replace(work / filename)
                        available = float(_probe(work / filename)["format"]["duration"])
                    used = min(frames, max(1, round(available * fps)))
                    voice.append(clip("Voice", filename, used))
                    if used < frames:
                        voice.append(
                            otio.schema.Gap(source_range=time_range(frames - used))
                        )
                else:
                    voice.append(otio.schema.Gap(source_range=time_range(frames)))
            for track in (video, overlays, voice, native_audio):
                timeline.tracks.append(track)
            # A separate lane permits arbitrary overlaps without changing timing.
            for kind, clips in imported_tracks.items():
                for c in clips:
                    track = otio.schema.Track(
                        name=kind.title(), kind=otio.schema.TrackKind.Audio
                    )
                    if c["start"]:
                        track.append(
                            otio.schema.Gap(
                                source_range=time_range(round(c["start"] * fps))
                            )
                        )
                    item = clip(
                        kind, stored[c["asset_id"]], max(1, round(c["duration"] * fps))
                    )
                    item.metadata["studio"] = {"linear_gain": c["gain"]}
                    track.append(item)
                    timeline.tracks.append(track)
            timeline_path = work / f"project.{language}.{slug}.otio"
            otio.adapters.write_to_file(timeline, str(timeline_path))
            # Parse with the actual interchange library before releasing the bundle.
            otio.adapters.read_from_file(str(timeline_path))
            if frame == primary_aspect:
                shutil.copy2(timeline_path, work / f"project.{language}.otio")
                _captions(shots, positions, fps, language, work)
        shutil.copy2(work / f"project.{languages[0]}.otio", work / "project.otio")
        checksum = {
            f.relative_to(work).as_posix(): _hash(f)
            for f in work.rglob("*")
            if f.is_file()
        }
        checksum.update({name: _hash(path) for path, name in media_rows})
        (work / "checksums.json").write_text(
            json.dumps(checksum, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        entries = [src for src in sorted(work.rglob("*")) if src.is_file()]
        archive_path = work / "final.zip"
        with zipfile.ZipFile(archive_path, "w", allowZip64=True) as archive:
            for src, name in media_rows:
                archive.write(src, name)
            for src in entries:
                archive.write(src, src.relative_to(work).as_posix())
        os.replace(archive_path, output_path)
    return output_path
