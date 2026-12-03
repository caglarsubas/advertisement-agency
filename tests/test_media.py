import hashlib
import io
import json
import subprocess
import zipfile
from pathlib import Path

import opentimelineio as otio
import pytest
from PIL import Image, ImageDraw

from studio.media import export_bundle, render_project
from studio.workers.inference import generate_local, local_capabilities


def ffmpeg(*args):
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-nostdin", "-y", *map(str, args)], check=True
    )


def studio_project():
    return {
        "id": "film",
        "version": 3,
        "title": "Forma",
        "languages": ["en", "tr"],
        "script": "INT. STUDIO — DAY\nA bottle.",
        "entities": [{"name": "Forma bottle"}],
        "assets": [],
        "timeline": {"tracks": []},
        "shots": [
            {
                "id": "first",
                "title": "Reveal",
                "description": "Clean morning light",
                "duration": 1.5,
                "approved": True,
                "voiceover": {"en": "Morning light.", "tr": "Gün ışığı."},
                "overlay": {"en": "Forma", "tr": "Gün ışığı"},
            },
            {
                "id": "last",
                "title": "Hold",
                "duration": 0.5,
                "approved": True,
                "voiceover": {},
            },
        ],
    }


def test_bilingual_preview_and_portable_edit(tmp_path):
    doc = studio_project()
    for lang, aspect, size in [("tr", "9:16", [360, 640]), ("en", "16:9", [640, 360])]:
        out = tmp_path / lang
        result = render_project(
            doc, {}, out, lang, aspect, "preview", {"burn_captions": True}
        )
        info = json.loads((out / result["manifest"]).read_text())
        assert info["size"] == size
        assert (
            info["duration"] == 2 and info["probe"]["streams"][0]["nb_frames"] == "48"
        )
        assert info["contains_storyboard"] and info["contains_scratch_voice"]
        assert abs(float(info["measured_lufs"]) + 16) < 1
        assert (
            doc["shots"][0]["voiceover"][lang] in (out / result["caption"]).read_text()
        )
        assert Path(result["voice_stem"]).name == result["voice_stem"]
        assert (
            info["sha256"][result["video"]]
            == hashlib.sha256((out / result["video"]).read_bytes()).hexdigest()
        )
    archive = export_bundle(doc, {}, tmp_path / "project.zip")
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        for lang in ("tr", "en"):
            edit = otio.adapters.read_from_string(
                z.read(f"project.{lang}.otio").decode(), adapter_name="otio_json"
            )
            assert edit.duration().to_seconds() == 2
            for segment in edit.find_clips():
                assert segment.media_reference.target_url in z.namelist()
        assert "INT. STUDIO" in z.read("screenplay.fountain").decode()


def test_approved_imports_tv_stems_and_actual_audio(tmp_path):
    doc = studio_project()
    # Give the source video a genuine embedded audio track, plus separate music and voice clips.
    video = tmp_path / "input.mp4"
    voice = tmp_path / "voice.wav"
    image = tmp_path / "frame.png"
    Image.new("RGB", (240, 100), "#3b775e").save(image)
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=160x90:r=25:d=0.8",
        "-f",
        "lavfi",
        "-i",
        "sine=f=200:r=48000:d=0.8",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        video,
    )
    ffmpeg("-f", "lavfi", "-i", "sine=f=440:r=48000:d=2", "-ac", 2, voice)
    doc["shots"][0].update(
        asset_id="v", composition={"16:9": "fit"}, camera_move="push-in"
    )
    doc["shots"][1].update(asset_id="i")
    doc["assets"] = [
        {"id": "v", "name": "video.mp4", "media_type": "video/mp4"},
        {"id": "i", "name": "frame.png", "media_type": "image/png"},
        {"id": "a", "name": "Edited voice take", "media_type": "audio/wav"},
    ]
    doc["timeline"]["tracks"] = [
        {
            "kind": "music",
            "clips": [{"asset_id": "a", "start": 0.75, "duration": 0.25, "gain": 0.2}],
        },
        {
            "kind": "voice",
            "clips": [{"asset_id": "a", "start": 0, "duration": 1.5, "language": "en"}],
        },
    ]
    paths = {"i": image, "v": video, "a": voice}
    out = tmp_path / "tv"
    result = render_project(
        doc, paths, out, "en", "16:9", "master", {"codec": "prores"}
    )
    manifest = json.loads((out / result["manifest"]).read_text())
    video_stream, audio_stream = manifest["probe"]["streams"]
    assert (
        video_stream["codec_name"],
        video_stream["pix_fmt"],
        video_stream["width"],
    ) == ("prores", "yuv422p10le", 1920)
    assert (
        audio_stream["codec_name"] == "pcm_s24le"
        and audio_stream["sample_rate"] == "48000"
    )
    assert manifest["shots"][0]["source_pixel_size"] == [160, 90]
    assert manifest["shots"][0]["camera_move"] == "push-in"
    assert manifest["shots"][0]["applied_camera_move"] == "static"
    assert (
        manifest["shots"][0]["voice_source"] == "timeline_voice"
        and manifest["shots"][0]["embedded_audio_mixed"]
    )
    assert (
        not manifest["contains_storyboard"] and not manifest["contains_scratch_voice"]
    )
    assert all((out / name).is_file() for name in manifest["stems"].values())
    # First source is intentionally short; the held final frame must still fill its approved duration.
    assert video_stream["nb_frames"] == "50"
    with pytest.raises(ValueError, match="voice recording"):
        render_project(
            doc, paths, tmp_path / "wrong-locale", "tr", "16:9", "master", {}
        )
    with zipfile.ZipFile(export_bundle(doc, paths, tmp_path / "assets.zip")) as z:
        export = json.loads(z.read("project.json"))
        for asset in export["assets"]:
            assert z.read(asset["url"]) == paths[asset["id"]].read_bytes()
            if asset["id"] == "a":
                assert asset["url"].endswith(".wav")
        assert all(z.read(k) is not None for k in json.loads(z.read("checksums.json")))


def test_render_failure_leaves_no_deliverables(tmp_path):
    doc = studio_project()
    with pytest.raises(ValueError, match="selected visual"):
        render_project(doc, {}, tmp_path / "draft", "en", "9:16", "master")
    assert not list((tmp_path / "draft").iterdir())
    doc["shots"][0]["asset_id"] = "missing"
    with pytest.raises(ValueError, match="unavailable"):
        render_project(doc, {}, tmp_path / "missing", "en", "9:16", "preview")
    assert not list((tmp_path / "missing").iterdir())


@pytest.mark.parametrize(
    "aspect,width,height,framing",
    [("16:9", 640, 360, "left"), ("9:16", 360, 640, "right")],
)
def test_one_second_still_moves_keep_composition_and_stationary_type(
    tmp_path, aspect, width, height, framing
):
    doc = studio_project()
    doc["languages"] = ["en"]
    plate = tmp_path / "plate.png"
    image = Image.new("RGB", (width * 2, height), (18, 21, 24))
    # The selected half contains a red vertical fiducial. A wrong crop loses it.
    center = (0 if framing == "left" else width) + width // 4
    ImageDraw.Draw(image).rectangle(
        (center - 5, height // 3, center + 5, 2 * height // 3), fill=(242, 4, 4)
    )
    image.save(plate)
    doc["assets"] = [{"id": "plate", "name": "plate.png", "media_type": "image/png"}]
    shared = dict(
        title="Plate",
        duration=1,
        approved=True,
        asset_id="plate",
        composition={aspect: framing},
        voiceover={"en": "One."},
        overlay={"en": "Studio"},
    )
    doc["shots"] = [
        dict(shared, id="legacy"),
        dict(shared, id="push", camera_move="push-in"),
        dict(shared, id="pull", camera_move="pull-back"),
    ]
    out = tmp_path / "render"
    render = render_project(
        doc, {"plate": plate}, out, "en", aspect, "preview", {"burn_captions": True}
    )
    meta = json.loads((out / render["manifest"]).read_text())
    names = ["static", "push-in", "pull-back"]
    assert [s["applied_camera_move"] for s in meta["shots"]] == names
    assert [s["frames"] for s in meta["shots"]] == [24] * 3
    assert all(
        s["asset_id"] == "plate" and s["aspect"] == aspect for s in meta["shots"]
    )
    raw = subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-i",
            str(out / render["video"]),
            "-map",
            "0:v:0",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ],
        check=True,
        capture_output=True,
    ).stdout
    frame_bytes = width * height * 3
    assert len(raw) == 72 * frame_bytes
    positions, type_boxes = [], []
    for i in range(72):
        pixels = raw[i * frame_bytes : (i + 1) * frame_bytes]
        line = pixels[(height // 2) * width * 3 : (height // 2 + 1) * width * 3]
        reds = [
            max(0, r - max(g, b) - 10)
            for r, g, b in zip(line[::3], line[1::3], line[2::3])
        ]
        assert sum(reds) > 100
        positions.append(sum(x * weight for x, weight in enumerate(reds)) / sum(reds))
        if i % 24 in (0, 12, 23):
            frame = Image.frombytes("RGB", (width, height), pixels)
            white = frame.getchannel("G").point(lambda x: 255 if x > 225 else 0)
            for y0, y1 in [(0, height // 3), (2 * height // 3, height)]:
                box = white.crop((0, y0, width, y1)).getbbox()
                assert box
                type_boxes.append(box)
    static, push, pull = positions[:24], positions[24:48], positions[48:]
    baseline, tight = width / 4, width / 4 * (1 - 0.06)
    assert max(abs(x - baseline) for x in static) < 0.7
    assert [push[0], push[-1], pull[0], pull[-1]] == pytest.approx(
        [baseline, tight, tight, baseline], abs=0.7
    )
    for move in (push, pull[::-1]):
        steps = [a - b for a, b in zip(move, move[1:])]
        assert min(steps) > -0.15 and max(steps) < 1
        assert len({round(x, 1) for x in move}) > 16
    for n, box in enumerate(type_boxes):
        assert box == pytest.approx(type_boxes[n % 2], abs=1)
    with zipfile.ZipFile(
        export_bundle(doc, {"plate": plate}, tmp_path / "cut.zip", aspect=aspect)
    ) as archive:
        edit = otio.adapters.read_from_string(
            archive.read("project.otio").decode(), adapter_name="otio_json"
        )
        clips = [c.metadata["studio"] for c in edit.tracks[0]]
        assert [c["camera_move"] for c in clips] == names
        assert [list(c["camera_zoom"]) for c in clips] == [
            [1.0, 1.0],
            [1.0, 1.06],
            [1.06, 1.0],
        ]
        assert [
            (c["start_frame"], c["frames"], c["aspect"], c["asset_id"]) for c in clips
        ] == [(n * 24, 24, aspect, "plate") for n in range(3)]


def test_portrait_take_reaches_master_provenance_and_edit(tmp_path):
    doc = studio_project()
    doc["languages"] = ["en"]
    paths = {"wide": tmp_path / "wide.png", "tall": tmp_path / "tall.png"}
    Image.new("RGB", (128, 72), "red").save(paths["wide"])
    Image.new("RGB", (72, 128), "blue").save(paths["tall"])
    doc["assets"] = [
        {"id": ref, "name": source.name, "media_type": "image/png"}
        for ref, source in paths.items()
    ]
    for shot in doc["shots"]:
        shot.update(asset_id="wide", duration=0.25, voiceover={})
    doc["shots"][0].update(aspect_assets={"9:16": "tall"}, source_start=2)
    archive = export_bundle(doc, paths, tmp_path / "edit.zip", aspect="9:16")
    with zipfile.ZipFile(archive) as z:
        refs = {a["id"]: a["url"] for a in json.loads(z.read("project.json"))["assets"]}
        assert z.read("project.otio") == z.read("project.en.9x16.otio")
        for frame, slug, selected, expected_size in [
            ("9:16", "9x16", "tall", (1080, 1920)),
            ("16:9", "16x9", "wide", (1920, 1080)),
        ]:
            out = tmp_path / slug
            result = render_project(doc, paths, out, "en", frame, "master")
            manifest = json.loads((out / result["manifest"]).read_text())
            first, fallback = manifest["shots"]
            assert (first["asset_id"], fallback["asset_id"]) == (selected, "wide")
            assert first["source_start"] == 0 and first["aspect_override"] == (
                frame == "9:16"
            )
            assert {row["id"] for row in manifest["source_assets"]} == {
                selected,
                "wide",
            }
            with Image.open(out / result["poster"]) as poster:
                r, _, b = poster.convert("RGB").getpixel(
                    (poster.width // 2, poster.height // 2)
                )
                assert (b > 180 and r < 60) if frame == "9:16" else (r > 180 and b < 60)
            edit = otio.adapters.read_from_string(
                z.read(f"project.en.{slug}.otio").decode(), adapter_name="otio_json"
            )
            assert edit.metadata["studio"]["aspect"] == frame
            first, fallback = edit.tracks[0]
            assert first.media_reference.target_url == refs[selected]
            assert first.source_range.start_time.value == 0
            assert fallback.media_reference.target_url == refs["wide"]
            assert first.metadata["studio"]["shared_asset_id"] == "wide"
            assert first.metadata["studio"]["aspect_assets"]["9:16"] == "tall"
            with Image.open(
                io.BytesIO(z.read(edit.tracks[1][0].media_reference.target_url))
            ) as overlay:
                assert overlay.size == expected_size


def test_model_generation_requires_operator_provisioning(tmp_path, monkeypatch):
    monkeypatch.delenv("STUDIO_WAN_METAL_DIR", raising=False)
    for kind, prefix, suffix in [
        ("image", "FLUX", ".png"),
        ("video", "WAN", ".mp4"),
        ("voice", "CHATTERBOX", ".wav"),
    ]:
        monkeypatch.delenv(f"STUDIO_{prefix}_MODEL_DIR", raising=False)
        assert not local_capabilities()[kind]["configured"]
        with pytest.raises(RuntimeError, match="Configure"):
            generate_local(kind, "A product in sunlight", tmp_path / ("take" + suffix))
    assert not list(tmp_path.iterdir())


def test_signer_failure_does_not_publish_unsigned_output(tmp_path, monkeypatch):
    from studio.workers.provenance import sign_delivery

    monkeypatch.setenv("STUDIO_C2PA_TOOL", str(tmp_path / "unavailable-tool"))
    monkeypatch.setenv("STUDIO_C2PA_SIGNER", "operator-signer")
    with pytest.raises(RuntimeError, match="unavailable"):
        sign_delivery(tmp_path / "input.mp4", tmp_path, 1, [])


def test_external_signing_when_configured(tmp_path):
    import os

    from studio.workers.provenance import sign_delivery

    if not os.getenv("STUDIO_C2PA_SIGNER"):
        pytest.skip("Set STUDIO_C2PA_SIGNER for real credential qualification")
    video = tmp_path / "visual.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=black:s=64x64:d=1", "-c:v", "libx264", video)
    result = sign_delivery(video, tmp_path, 42, [], includes_generated=True)
    assert result["asset_hash_verified"] and result["claim_signature_verified"]


def test_video_take_review_checks_encoded_coverage_and_hd_frames(tmp_path):
    doc = studio_project()
    doc["shots"] = [dict(id="cup", title="Lift the cup", duration=1, voiceover={})]
    settings = dict(fps=24, preview_height=720, require_video_takes=True)
    with pytest.raises(ValueError, match="needs a video take"):
        render_project(
            doc, {}, tmp_path / "storyboard", "en", "16:9", "preview", settings
        )
    plate = tmp_path / "cup.png"
    Image.new("RGB", (160, 90), "brown").save(plate)
    shot = doc["shots"][0]
    shot.update(asset_id="a", camera_move="push-in")
    doc["assets"] = [dict(id="a", name="cup.png", media_type="image/png")]
    with pytest.raises(ValueError, match="needs a video take"):
        render_project(
            doc, {"a": plate}, tmp_path / "still", "en", "16:9", "preview", settings
        )
    # Audio lasts longer than the picture. Checking the container duration would pass this by mistake.
    take = tmp_path / "coffee.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=160x90:r=24:d=1",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=48000:cl=stereo:d=2",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        take,
    )
    doc["assets"] = [dict(id="a", name="coffee.mp4", media_type="video/mp4")]
    shot["source_start"] = 0.5
    with pytest.raises(ValueError, match="longer video take"):
        render_project(
            doc, {"a": take}, tmp_path / "short", "en", "9:16", "preview", settings
        )
    shot["duration"] = 0.5
    out = tmp_path / "full"
    outputs = render_project(doc, {"a": take}, out, "en", "9:16", "preview", settings)
    manifest = json.loads((out / outputs["manifest"]).read_text())
    assert manifest["size"] == [720, 1280]
    assert manifest["shots"][0]["held_frames"] == 0
    assert manifest["probe"]["streams"][0]["nb_frames"] == "12"
