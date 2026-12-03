import hashlib
import json
import shutil
import subprocess

import pytest
from pydantic import ValidationError

from studio.conformance import recipient_settings, validate_delivery, write_report
from studio.media import _measure, _probe


def encoded(folder, silent=False):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and FFprobe are required for encoded delivery checks")
    file = folder / "cut.mp4"
    audio = "anullsrc=r=48000:cl=stereo" if silent else "sine=f=700:r=48000"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=s=288x160:r=25",
            "-f",
            "lavfi",
            "-i",
            audio,
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(file),
        ],
        check=True,
        timeout=15,
    )
    _, actual = _measure(file, -23, -1)
    manifest = {
        "probe": _probe(file),
        "measured_lufs": actual["input_i"],
        "measured_true_peak_dbtp": actual["input_tp"],
        "sha256": {"cut.mp4": hashlib.sha256(file.read_bytes()).hexdigest()},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest))
    (folder / "captions.en.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nDialogue.\n"
    )
    (folder / "captions.en.vtt").write_text(
        "WEBVTT\n\n1\n00:00:00.000 --> 00:00:02.000\nDialogue.\n"
    )
    outputs = {
        "manifest": "manifest.json",
        "video": "cut.mp4",
        "caption": "captions.en.srt",
        "vtt": "captions.en.vtt",
    }
    spec = {
        "recipient": "Test recipient",
        "specification": "Fixture sheet v3",
        "width": 288,
        "height": 160,
        "fps": "25",
        "codec": "h264",
        "duration_seconds": 2,
        "duration_tolerance_frames": 0,
        "loudness_lufs": -23 if silent else float(actual["input_i"]),
        "loudness_tolerance_lu": 0,
        "maximum_true_peak_dbtp": -1 if silent else float(actual["input_tp"]),
        "captions": ["srt", "vtt"],
    }
    return {
        "id": "fixture",
        "version": 3,
        "duration": 2,
        "delivery": {"16:9": {"recipient_profile": spec}},
    }, outputs


def test_exact_media_and_timed_captions(tmp_path):
    doc, outputs = encoded(tmp_path)
    report = write_report(doc, tmp_path, outputs, "en", "16:9", "master")
    assert report["status"] == "passed" and not report["failures"]
    assert (
        report["measurements"]["integrated_lufs"] is not None and report["video_sha256"]
    )
    assert json.loads((tmp_path / report["filename"]).read_text()) == report
    assert report["recipient_acceptance"] == "unverified"
    doc["delivery"]["16:9"]["recipient_profile"]["manual_requirements"] = [
        "Review caption spelling"
    ]
    report = write_report(doc, tmp_path, outputs, "en", "16:9", "master")
    assert (
        report["status"] == "manual_pending" and report["measured_status"] == "passed"
    )
    assert report["manual_review"] == [
        {"requirement": "Review caption spelling", "status": "pending"}
    ]
    assert (
        write_report(doc, tmp_path, outputs, "en", "16:9", "preview")["status"]
        == "preview_only"
    )


def test_encoded_mismatches_block_and_report_each_failure(tmp_path):
    doc, outputs = encoded(tmp_path)
    spec = doc["delivery"]["16:9"]["recipient_profile"]
    spec.update(
        width=1920,
        fps="24000/1001",
        codec="prores",
        duration_seconds=1,
        loudness_lufs=-35,
        maximum_true_peak_dbtp=-50,
    )
    (tmp_path / outputs["caption"]).write_text("")
    (tmp_path / outputs["vtt"]).write_text(
        "WEBVTT\n\n00:00:00.000 --> 00:00:03.100\nUnbounded cue.\n"
    )
    report = write_report(doc, tmp_path, outputs, "en", "16:9", "master")
    assert report["status"] == "failed"
    assert set(report["failures"]) == {
        "dimensions",
        "frame_rate",
        "picture_codec",
        "container_duration",
        "picture_duration",
        "integrated_loudness",
        "true_peak",
        "captions_srt",
        "captions_vtt",
    }
    report = write_report(doc, tmp_path, outputs, "en", "9:16", "master")
    assert report["status"] == "unconfigured" and report["checks"] == []
    assert validate_delivery({"16:9": {"custom_setting": 123}}) == {
        "16:9": {"custom_setting": 123}
    }


def test_explicit_silence_without_masking_missing_measurements(tmp_path):
    doc, outputs = encoded(tmp_path, silent=True)
    spec = doc["delivery"]["16:9"]["recipient_profile"]
    assert (
        write_report(doc, tmp_path, outputs, "en", "16:9", "master")["status"]
        == "failed"
    )
    spec["allow_silence"] = True
    assert (
        write_report(doc, tmp_path, outputs, "en", "16:9", "master")["status"]
        == "passed"
    )
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["measured_true_peak_dbtp"] = None
    path.write_text(json.dumps(manifest))
    assert (
        write_report(doc, tmp_path, outputs, "en", "16:9", "master")["status"]
        == "failed"
    )


def test_profile_bounds_and_supported_encoder_controls(tmp_path):
    doc, _ = encoded(tmp_path)
    spec = doc["delivery"]["16:9"]["recipient_profile"]
    settings = recipient_settings(doc, "16:9", "master")
    assert (
        settings["codec"] == "h264"
        and settings["fps"] == 25
        and settings["target_lufs"] == spec["loudness_lufs"]
    )
    assert (
        recipient_settings(doc, "16:9", "preview")
        == recipient_settings(doc, "9:16", "master")
        == {}
    )
    for bad in ("25/0", "0", "nonsense", "24001/10"):
        spec["fps"] = bad
        with pytest.raises(ValidationError):
            validate_delivery(doc["delivery"])
