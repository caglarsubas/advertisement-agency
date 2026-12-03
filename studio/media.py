"""Shot-based FFmpeg assembly and portable editorial handoff."""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import tempfile
from pathlib import Path

from PIL import Image, ImageCms, ImageOps

from .domain import asset_lineage, picture_for, still_camera
from .workers.audio import _audio_track, _measure, _timeline_audio
from .workers.boards import board, titles
from .workers.exchange import export_bundle as export_bundle
from .workers.media_io import (
    MEDIA_INPUT,
    _captions,
    _ff,
    _frames,
    _hash,
    _local,
    _probe,
    _source,
    _voice,
)


def _layout_filter(size, placement, scale_options=""):
    w, h = size
    direction = str(placement).lower().strip()
    if direction in ("fit", "contain"):
        return f"scale={w}:{h}{scale_options}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
    x = {"left": "0", "right": "iw-ow"}.get(direction, "(iw-ow)/2")
    y = {"top": "0", "bottom": "ih-oh"}.get(direction, "(ih-oh)/2")
    return f"scale={w}:{h}{scale_options}:force_original_aspect_ratio=increase:force_divisible_by=2,crop={w}:{h}:{x}:{y}"


def _still_move(camera, frames):
    start, end = camera["camera_zoom"]
    if start == end:
        return ""
    # perspective evaluates 'on' from 1 and resamples fractional positions.
    # Expand about the center of the already composed frame before adding graphics.
    margin = f"(({start}-1)+({end}-{start})*(on-1)/{frames - 1})/2"
    left, right = f"-W*({margin})", f"W*(1+({margin}))"
    top, bottom = f"-H*({margin})", f"H*(1+({margin}))"
    return (
        ",format=yuv444p,perspective=sense=destination:eval=frame:interpolation=cubic"
        f":x0={left}:y0={top}:x1={right}:y1={top}"
        f":x2={left}:y2={bottom}:x3={right}:y3={bottom}"
    )


def _picture(
    project, shot, index, size, aspect, fps, frames, paths, work, profile, codec, lang
):
    ref = picture_for(shot, aspect) or shot.get("keyframe_id")
    layout = shot.get("composition", {}).get(aspect, "center")
    audio = None
    native_size = None
    native_seconds = None
    source_start = 0.0
    still_profile = "sRGB still (no embedded ICC profile)"
    video_stream = {}
    if ref:
        source = _source(paths, ref)
        row = next((a for a in project.get("assets", []) if a["id"] == ref), {})
        is_image = row.get("media_type", "").startswith("image/") or (
            not row and source.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
        )
        if is_image:
            with Image.open(source) as original:
                picture = ImageOps.exif_transpose(original)
                if original.info.get("icc_profile"):
                    profile_data = ImageCms.ImageCmsProfile(
                        io.BytesIO(original.info["icc_profile"])
                    )
                    try:
                        picture = ImageCms.profileToProfile(
                            picture,
                            profile_data,
                            ImageCms.createProfile("sRGB"),
                            outputMode="RGB",
                        )
                    except ImageCms.PyCMSError as exc:
                        raise ValueError(
                            "Convert the source image to an RGB working profile before rendering"
                        ) from exc
                    still_profile = "Embedded ICC converted to sRGB"
                else:
                    picture = picture.convert("RGB")
                native_size = list(picture.size)
                picture.thumbnail((max(size) * 3, max(size) * 3))
                picture.save(work / f"{index}-source.png")
            source = work / f"{index}-source.png"
            treatment = "selected_keyframe"
        else:
            source_info = _probe(source)
            native_seconds = float(source_info["format"]["duration"])
            source_start = float(shot.get("source_start", 0))
            if source_start >= native_seconds:
                raise ValueError("Trim starts beyond the source video")
            streams = source_info["streams"]
            video_stream = next(
                (s for s in streams if s["codec_type"] == "video"), None
            )
            if not video_stream:
                raise ValueError(f"Asset {ref} has no video stream")
            native_size = [video_stream["width"], video_stream["height"]]
            if profile.get("keep_clip_audio", True) and any(
                s["codec_type"] == "audio" for s in streams
            ):
                audio = source
            treatment = "selected_video"
    else:
        is_image = True
        source = work / f"{index}-board.png"
        board(project, shot, index, size).save(source)
        treatment = "illustrated_storyboard"
    video_only = profile.get("require_video_takes", False)
    if video_only and is_image:
        raise ValueError(f"{shot['title']} needs a video take for this cut")
    copy = "" if profile.get("clean") else _local(shot.get("overlay"), lang)
    caption = (
        _local(shot.get("voiceover"), lang)
        if profile.get("burn_captions") and not profile.get("clean")
        else ""
    )
    logo_id = profile.get("logo_asset_id") if not profile.get("clean") else None
    logo = _source(paths, logo_id) if logo_id else None
    duration = frames / fps
    in_args = (
        ["-framerate", fps, "-i", source]
        if is_image
        else [*MEDIA_INPUT, "-ss", f"{source_start:.8f}", "-i", source]
    )
    # Convert SDR colors before assigning delivery metadata. Reject HDR input until a supervised tone map is available.
    if video_stream.get("color_transfer") in ("smpte2084", "arib-std-b67"):
        raise ValueError(
            "Supply an SDR trim of the HDR source for this Rec.709 delivery profile"
        )
    options = ":out_color_matrix=bt709:out_range=tv" if is_image else ""
    filter_graph = f"[0:v:0]fps={fps},{_layout_filter(size, layout, options)},setsar=1"
    camera = still_camera(shot, treatment == "selected_keyframe", frames)
    if camera["applied_camera_move"] != "static":
        filter_graph += f",tpad=stop_mode=clone:stop={frames - 1}" + _still_move(
            camera, frames
        )
    color_assumption = None
    if is_image:
        correction = "ispace=bt709:iprimaries=bt709:itrc=iec61966-2-1:irange=tv"
        color_assumption = still_profile
        filter_graph += ",format=yuv444p10le"
    else:
        properties = [
            ("color_space", "ispace"),
            ("color_primaries", "iprimaries"),
            ("color_transfer", "itrc"),
        ]
        missing = [
            setting + "=bt709"
            for source, setting in properties
            if video_stream.get(source) in ("unknown", "reserved", None)
        ]
        correction = ":".join(missing)
        if missing:
            color_assumption = "Unspecified SDR color properties assumed Rec.709"
    filter_graph += ",colorspace=all=bt709:range=tv" + (
        ":" + correction if correction else ""
    )
    if not is_image and not video_only:
        filter_graph += f",tpad=stop_mode=clone:stop_duration={duration:.6f}"
    if treatment == "selected_keyframe" and camera["applied_camera_move"] == "static":
        filter_graph += f",tpad=stop_mode=clone:stop={frames - 1}"
    if treatment == "illustrated_storyboard":
        filter_graph += (
            f",zoompan=z='1+0.045*on/{max(1, frames - 1)}':x='iw/2-iw/zoom/2':"
            f"y='ih/2-ih/zoom/2':d={frames}:s={size[0]}x{size[1]}:fps={fps}"
        )
    pixel_format = "yuv422p10le" if codec == "prores" else "yuv420p"
    overlay_format = "yuv422p10" if codec == "prores" else "yuv420"
    filter_graph += f",format={pixel_format}[base]"
    if copy or caption or logo:
        overlay = work / f"{index}-titles.png"
        titles(size, copy, caption, logo).save(overlay)
        in_args += ["-i", overlay]
        filter_graph += (
            f";[base][1:v]overlay=eof_action=repeat:format={overlay_format}[out]"
        )
        stream = "[out]"
    else:
        stream = "[base]"
    segment = work / f"picture-{index:05d}.mov"
    encode = (
        ["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"]
        if codec == "prores"
        else [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
        ]
    )
    _ff(
        [
            *in_args,
            "-filter_complex",
            filter_graph,
            "-map",
            stream,
            "-an",
            "-frames:v",
            frames,
            *encode,
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-color_range",
            "tv",
            "-threads",
            "4",
            "-video_track_timescale",
            fps * 1000,
            segment,
        ]
    )
    if video_only:
        encoded = _probe(segment)["streams"][0]
        if int(encoded.get("nb_frames") or 0) != frames:
            raise ValueError(
                f"{shot['title']} needs a longer video take or a shorter edit"
            )
    return (
        segment,
        audio,
        {
            "id": shot["id"],
            "frames": frames,
            "source": treatment,
            "asset_id": ref,
            "aspect": aspect,
            **camera,
            "aspect_override": bool((shot.get("aspect_assets") or {}).get(aspect)),
            "composition": layout,
            "source_pixel_size": native_size,
            "source_video_seconds": native_seconds,
            "source_start": source_start,
            "held_frames": max(0, frames - round((native_seconds - source_start) * fps))
            if native_seconds
            else 0,
            "color_assumption": color_assumption,
            "embedded_audio_mixed": audio is not None,
        },
    )


def _assemble(project, paths, out, work, language, aspect, mode, profile):
    if (
        mode not in ("preview", "master", "broadcast")
        or aspect not in ("16:9", "9:16")
        or language not in ("en", "tr")
    ):
        raise ValueError("Unsupported render mode, language or aspect")
    is_broadcast = mode == "broadcast" or profile.get("codec") == "prores"
    codec = "prores" if is_broadcast else "h264"
    fps = int(profile.get("fps", 25 if is_broadcast else 24))
    if fps not in (24, 25, 30):
        raise ValueError("FPS must be 24, 25 or 30")
    height = int(profile.get("preview_height", 360)) if mode == "preview" else 1080
    if height not in (360, 720, 1080):
        raise ValueError("Choose a preview resolution of 360p, 720p or 1080p")
    size = (height * 16 // 9, height)
    if aspect == "9:16":
        size = size[::-1]
    shots = project["shots"]
    positions = _frames(shots, fps)
    total = sum(n for _, n in positions) / fps
    if mode != "preview" and any(
        not picture_for(s, aspect) or not s.get("approved") for s in shots
    ):
        raise ValueError("A master requires an approved selected visual for every shot")
    tracks = _timeline_audio(project, paths, language, total)
    timeline_voices = list(tracks["voice"])
    visuals, segment_files = [], []
    for index, (shot, (start, count)) in enumerate(zip(shots, positions)):
        seg, clip_audio, metadata = _picture(
            project,
            shot,
            index,
            size,
            aspect,
            fps,
            count,
            paths,
            work,
            profile,
            codec,
            language,
        )
        segment_files.append(seg)
        offset, duration = start / fps, count / fps
        if clip_audio:
            tracks["effects"].append(
                dict(
                    path=clip_audio,
                    source_start=metadata["source_start"],
                    asset_id=metadata["asset_id"],
                    shot_id=shot["id"],
                    start=offset,
                    duration=duration,
                    gain=1,
                )
            )
        vo = _local(shot.get("voiceover"), language)
        voice_ref = _local(shot.get("voice_asset_id"), language)
        override = any(
            c["start"] <= offset + 0.5 / fps
            and c["start"] + c["duration"] >= offset + duration - 0.5 / fps
            and c["gain"] > 0
            for c in timeline_voices
        )
        if not override and (voice_ref or vo):
            if voice_ref:
                src = _source(paths, voice_ref)
                metadata["voice_source"] = voice_ref
                voice_seconds = float(_probe(src)["format"]["duration"])
                metadata["voice_source_seconds"] = voice_seconds
                metadata["voice_trimmed"] = voice_seconds > duration + 0.5 / fps
                speed = 1.0
            else:
                if mode != "preview":
                    raise ValueError(
                        f"Select a cleared {language} voice recording for {shot['title']} before mastering"
                    )
                src = work / f"speech-{index}.wav"
                _voice(vo, language, src)
                available = float(_probe(src)["format"]["duration"])
                speed = max(1.0, available / duration)
                metadata["voice_source"] = "espeak_ng_scratch"
                metadata["scratch_tempo"] = round(speed, 3)
                if speed > 3:
                    raise ValueError(
                        f"Shorten the {language} narration or extend shot {shot['title']}"
                    )
            tracks["voice"].append(
                dict(
                    path=src,
                    asset_id=voice_ref or None,
                    shot_id=shot["id"],
                    start=offset,
                    duration=duration,
                    gain=1,
                    speed=speed,
                )
            )
        elif override:
            metadata["voice_source"] = "timeline_voice"
        metadata["start_frame"] = start
        visuals.append(metadata)
    stems = {}
    silence = None
    active = []
    for kind in ("voice", "music", "effects"):
        target = out / f"{kind}.{language}.wav"
        if not tracks[kind] and silence:
            try:
                os.link(silence, target)
            except OSError:
                shutil.copyfile(silence, target)
        else:
            _audio_track(tracks[kind], total, target)
            if tracks[kind]:
                active.append(target)
            else:
                silence = target
        stems[kind] = target.name
    if len(active) <= 1:
        mix = active[0] if active else silence
    else:
        mix = work / "mix.wav"
        _audio_track(
            [dict(path=path, start=0, duration=total, gain=1) for path in active],
            total,
            mix,
        )
    (work / "cuts.txt").write_text("".join(f"file '{s.name}'\n" for s in segment_files))
    target_lufs = float(profile.get("target_lufs", -23 if is_broadcast else -16))
    true_peak = float(profile.get("true_peak", -1.0))
    if not (-40 <= target_lufs <= -5 and -9 <= true_peak <= 0):
        raise ValueError("Loudness target or true peak is outside the supported range")
    effect, measurement = _measure(mix, target_lufs, true_peak)
    audio_filter = []
    if math.isfinite(float(measurement["input_i"])) and math.isfinite(
        float(measurement["input_thresh"])
    ):
        params = {
            "measured_I": "input_i",
            "measured_TP": "input_tp",
            "measured_LRA": "input_lra",
            "measured_thresh": "input_thresh",
            "offset": "target_offset",
        }
        effect += (
            "".join(f":{k}={measurement[v]}" for k, v in params.items())
            + ":linear=true"
        )
        audio_filter = ["-af", effect]
    extension = "mov" if is_broadcast else "mp4"
    video = f"{mode}.{language}.{aspect.replace(':', 'x')}.{extension}"
    _ff(
        [
            "-f",
            "concat",
            "-safe",
            "1",
            "-i",
            work / "cuts.txt",
            "-i",
            mix,
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c:v",
            "copy",
            *audio_filter,
            "-c:a",
            "pcm_s24le" if is_broadcast else "aac",
            "-ar",
            48000,
            "-ac",
            2,
            "-metadata:s:a:0",
            "language=" + ("tur" if language == "tr" else "eng"),
            "-movflags",
            "+faststart",
            out / video,
        ]
    )
    _captions(shots, positions, fps, language, out)
    from .workers.provenance import sign_delivery

    source_ids = {x["asset_id"] for x in visuals if x["asset_id"]}
    source_ids.update(
        x["voice_source"] for x in visuals if x.get("voice_source") in paths
    )
    source_ids.update(
        c["asset_id"] for clips in tracks.values() for c in clips if c.get("asset_id")
    )
    if profile.get("logo_asset_id") and not profile.get("clean"):
        source_ids.add(profile["logo_asset_id"])
    source_lineage = asset_lineage(project.get("assets", []), source_ids)
    evidence = []
    for asset in project.get("assets", []):
        if asset["id"] in source_lineage:
            row = {
                k: asset[k]
                for k in (
                    "id",
                    "name",
                    "media_type",
                    "source",
                    "rights",
                    "territory",
                    "expiry",
                    "provenance",
                )
                if k in asset
            }
            row["sha256"] = asset.get("sha256") or _hash(_source(paths, asset["id"]))
            row["used_directly"] = asset["id"] in source_ids
            evidence.append(row)
    signature = sign_delivery(
        out / video,
        work,
        project.get("version"),
        [a["sha256"] for a in evidence],
        includes_generated=any("generat" in a.get("source", "") for a in evidence),
    )
    final_probe = _probe(out / video)
    _, actual = _measure(out / video, target_lufs, true_peak)
    manifest = {
        "schema_version": 1,
        "project_id": project.get("id"),
        "project_version": project.get("version"),
        "mode": mode,
        "profile": profile,
        "source_assets": evidence,
        "audio_timeline": {
            kind: [{k: v for k, v in c.items() if k != "path"} for c in clips]
            for kind, clips in tracks.items()
        },
        "c2pa": signature,
        "language": language,
        "aspect": aspect,
        "size": size,
        "fps": fps,
        "duration": total,
        "video": video,
        "shots": visuals,
        "stems": stems,
        "probe": final_probe,
        "target_lufs": target_lufs,
        "measured_lufs": actual["input_i"],
        "measured_true_peak_dbtp": actual["input_tp"],
        "contains_storyboard": any(
            s["source"] == "illustrated_storyboard" for s in visuals
        ),
        "contains_scratch_voice": any(
            s.get("voice_source") == "espeak_ng_scratch" for s in visuals
        ),
    }
    _ff(["-i", out / video, "-frames:v", "1", out / "poster.jpg"])
    manifest["sha256"] = {f.name: _hash(f) for f in out.iterdir() if f.is_file()}
    (out / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return {
        "video": video,
        "caption": f"captions.{language}.srt",
        "vtt": f"captions.{language}.vtt",
        "manifest": "manifest.json",
        "poster": "poster.jpg",
        "stems": stems,
        **{f"{k}_stem": v for k, v in stems.items()},
        "duration": total,
        "mode": mode,
        "aspect": aspect,
        "language": language,
    }


def render_project(
    project: dict,
    asset_paths: dict[str, Path],
    output_dir: Path,
    language: str,
    aspect: str,
    mode: str,
    profile: dict | None = None,
) -> dict:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_dir) as tmp:
        work = Path(tmp)
        staged = work / "staged"
        staged.mkdir()
        result = _assemble(
            project, asset_paths, staged, work, language, aspect, mode, profile or {}
        )
        # Publish the manifest last so job recovery never accepts an incomplete deliverable.
        for file in sorted(staged.iterdir(), key=lambda p: p.name == "manifest.json"):
            os.replace(file, output_dir / file.name)
    return result
