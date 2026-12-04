import hashlib
import subprocess

import pytest

from studio.workers import shot_repair
from studio.workers.media_io import _ff


def create_clip(path, visual, rate, duration, *, audio=False):
    args = ["-f", "lavfi", "-i", visual]
    if audio:
        args.extend(["-f", "lavfi", "-i", "sine=f=900:r=48000"])
    _ff(
        [
            *args,
            "-t",
            str(duration),
            "-r",
            str(rate),
            "-c:v",
            "libx264",
            "-qp",
            "0",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            path,
        ]
    )


def payload_hash(path, selector):
    return subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            path,
            "-map",
            selector,
            "-c",
            "copy",
            "-f",
            "hash",
            "-",
        ]
    )


def decoded_frames(path):
    return subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-f", "framemd5", "-"]
    ).splitlines()


def item(category, first, last, description="bad frame"):
    return dict(
        category=category,
        start_frame=first,
        end_frame=last,
        description=description,
        severity="critical",
    )


def test_two_isolated_flashes_repaired_without_changing_other_pictures_or_audio(
    tmp_path,
):
    clean = tmp_path / "clean.mp4"
    parent = tmp_path / "parent.mp4"
    candidate = tmp_path / "candidate.mp4"
    visual = "color=c=blue:s=96x64:r=12"
    create_clip(clean, visual, 12, 1, audio=True)
    create_clip(
        parent,
        visual + ",drawbox=c=white:t=fill:enable='eq(n,2)+eq(n,9)'",
        12,
        1,
        audio=True,
    )
    baseline = decoded_frames(parent)
    result = shot_repair.generate_candidate(
        candidate,
        prompt="Blue field",
        aspect="16:9",
        duration=1,
        seed=12,
        parent=parent,
        findings=[item("luminance_flash", 2, 2), item("luminance_flash", 9, 9)],
    )
    assert result["uses_model"] is False
    assert result["repaired_frames"] == [2, 9]
    assert result["sha256"] == hashlib.sha256(candidate.read_bytes()).hexdigest()
    assert decoded_frames(candidate) == decoded_frames(clean)
    assert baseline == decoded_frames(parent) and baseline != decoded_frames(candidate)
    assert payload_hash(parent, "a") == payload_hash(candidate, "a")


@pytest.mark.parametrize("partial", [False, True])
def test_semantic_retake_receives_evidence_and_reuses_original_timing_and_sound(
    tmp_path, monkeypatch, partial
):
    parent = tmp_path / "parent.mp4"
    output = tmp_path / "candidate.mp4"
    create_clip(parent, "color=c=blue:s=96x64:r=12", 12, 1, audio=True)
    if partial:
        monkeypatch.setenv("STUDIO_WAN_METAL_DIR", str(tmp_path))
    else:
        monkeypatch.delenv("STUDIO_WAN_METAL_DIR", raising=False)

    def make(kind, prompt, generated, **kwargs):
        assert kind == "video"
        interval = "0.083–0.250 s" if partial else "0.167–0.333 s"
        assert interval in prompt and "finger merges into paper" in prompt
        assert "taking the cup" in prompt and kwargs["seed"] == 123
        assert kwargs["reference"].is_file()
        if partial:
            assert kwargs["end_reference"].is_file()
        else:
            assert kwargs["end_reference"] is None
        create_clip(generated, "color=c=green:s=144x96:r=8", 8, 1)
        return {"model": "test", "revision": "1"}

    monkeypatch.setattr(shot_repair, "generate_local", make)
    result = shot_repair.generate_candidate(
        output,
        prompt="A customer taking the cup.",
        aspect="16:9",
        duration=5,
        seed=123,
        parent=parent,
        findings=[item("contact", 2, 4, "finger merges into paper")],
    )
    assert result["method"] == (
        "anchored_interval_retake" if partial else "conditioned_retake"
    )
    assert result["uses_model"] is True
    assert result["parent_sha256"] == hashlib.sha256(parent.read_bytes()).hexdigest()
    assert result["frames"] == 12 and result["duration_seconds"] == 1
    assert (
        shot_repair._picture(output)["times"] == shot_repair._picture(parent)["times"]
    )
    assert payload_hash(parent, "a") == payload_hash(output, "a")
    # Only flagged frames should change when local healthy anchors are available.
    rgb = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            output,
            "-map",
            "0:v:0",
            "-vf",
            "scale=1:1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    green = [i // 3 for i in range(0, len(rgb), 3) if rgb[i + 1] > rgb[i + 2]]
    assert green == ([2, 3, 4] if partial else list(range(12)))


def test_corrected_opening_drives_one_whole_take_at_original_cadence(
    tmp_path, monkeypatch
):
    parent = tmp_path / "parent.mp4"
    destination = tmp_path / "candidate.mp4"
    corrected = tmp_path / "corrected.png"
    create_clip(parent, "color=c=blue:s=96x64:r=32", 32, 0.5, audio=True)
    _ff(["-f", "lavfi", "-i", "color=c=yellow:s=96x64", "-frames:v", "1", corrected])
    ending = shot_repair._anchor(
        parent, 15, tmp_path / "original-ending.png"
    ).read_bytes()
    monkeypatch.setenv("STUDIO_WAN_METAL_DIR", str(tmp_path))
    poses = []

    def retake(kind, instruction, path, **settings):
        assert settings["reference"] == corrected
        assert settings["end_reference"].read_bytes() == ending
        assert settings["duration"] == 1
        assert "0.000–0.500 s" in instruction and "fifth digit" in instruction
        # Each of the 16 generated poses has its own luminance. The 32 fps
        # presentation must use each once, including the final pose.
        create_clip(path, "nullsrc=s=96x64:r=16,geq=lum='32+8*N':cb=128:cr=128", 16, 1)
        poses.extend(
            row.split(b",")[-1]
            for row in decoded_frames(path)
            if not row.startswith(b"#")
        )
        return {"model": "fixture"}

    monkeypatch.setattr(shot_repair, "generate_local", retake)
    result = shot_repair.generate_candidate(
        destination,
        prompt="One continuous handoff.",
        parent=parent,
        corrected_opening=corrected,
        findings=[item("anatomy", 0, 8, "fifth digit")],
        aspect="16:9",
        seed=13,
        duration=0.5,
    )
    assert result["method"] == "corrected_opening_retake"
    assert (
        result["corrected_opening_sha256"]
        == hashlib.sha256(corrected.read_bytes()).hexdigest()
    )
    assert result["source_anchor_frames"] == [15]
    assert result["applied_frame_ranges"] == [[0, 15]]
    assert (
        shot_repair._picture(parent)["times"]
        == shot_repair._picture(destination)["times"]
    )
    assert payload_hash(parent, "a") == payload_hash(destination, "a")
    assert len(set(poses)) == 16
    assert [
        row.split(b",")[-1]
        for row in decoded_frames(destination)
        if not row.startswith(b"#")
    ] == poses


def test_reject_bad_finding_without_overwriting_destination(tmp_path):
    parent = tmp_path / "parent.mp4"
    destination = tmp_path / "previous.mp4"
    create_clip(parent, "color=s=96x64:r=12", 12, 1)
    destination.write_bytes(b"prior candidate")
    with pytest.raises(ValueError, match="outside"):
        shot_repair.generate_candidate(
            destination,
            prompt="reach",
            aspect="16:9",
            duration=1,
            seed=1,
            parent=parent,
            findings=[item("anatomy", 3, 12)],
        )
    assert destination.read_bytes() == b"prior candidate"


def test_sparse_findings_generate_one_locally_anchored_performance(
    tmp_path, monkeypatch
):
    parent = tmp_path / "parent.mp4"
    output = tmp_path / "repair.mp4"
    create_clip(parent, "testsrc2=s=96x64:r=32", 32, 85 / 32, audio=True)
    monkeypatch.setenv("STUDIO_WAN_METAL_DIR", str(tmp_path))
    expected = [
        shot_repair._anchor(parent, n, tmp_path / f"pose-{n}.png").read_bytes()
        for n in (63, 66)
    ]
    calls = []

    def retake(kind, instruction, clip, **settings):
        calls.append(instruction)
        assert "cup contact" in instruction and "unrelated" not in instruction
        assert settings["reference"].read_bytes() == expected[0]
        assert settings["end_reference"].read_bytes() == expected[1]
        assert round(settings["duration"] * 16) == 4
        create_clip(clip, "color=c=green:s=96x64:r=16", 16, settings["duration"])
        return {"model": "fixture", "revision": "1"}

    monkeypatch.setattr(shot_repair, "generate_local", retake)
    findings = [
        item("freeze", 2, 3, "unrelated A"),
        item("motion", 23, 23, "unrelated B"),
        item("scene_continuity", 44, 44, "unrelated C"),
        dict(item("contact", 64, 64, "cup contact"), origin="editor"),
        item("motion", 65, 65, "cup contact trajectory"),
        item("motion", 79, 79, "unrelated D"),
    ]
    result = shot_repair.generate_candidate(
        output,
        parent=parent,
        findings=findings,
        prompt="A cafe handoff.",
        aspect="16:9",
        duration=85 / 32,
        seed=123,
    )
    assert len(calls) == 1
    assert result["applied_frame_ranges"] == [[64, 65]]
    assert result["retake_interval"] == result["source_anchor_frames"] == [63, 66]
    before = [row for row in decoded_frames(parent) if not row.startswith(b"#")]
    after = [row for row in decoded_frames(output) if not row.startswith(b"#")]
    assert len(before) == len(after) == 85
    assert [n for n, (a, b) in enumerate(zip(before, after)) if a != b] == [64, 65]
    assert (
        shot_repair._picture(parent)["times"] == shot_repair._picture(output)["times"]
    )
    assert payload_hash(parent, "a") == payload_hash(output, "a")


def test_endpoint_faults_keep_scene_identity_and_ordered_parent_anchors(
    tmp_path, monkeypatch
):
    parent = tmp_path / "parent.mp4"
    output = tmp_path / "candidate.mp4"
    # Each frame has a distinct luminance value. Verify the exact source poses sent to the model.
    create_clip(parent, "color=s=96x64:r=12,geq=lum='32+N*8':cb=128:cr=128", 12, 1)
    monkeypatch.setenv("STUDIO_WAN_METAL_DIR", str(tmp_path))
    from PIL import Image

    references = []
    for n in (2, 9):
        path = shot_repair._anchor(parent, n, tmp_path / f"reference-{n}.png")
        with Image.open(path) as img:
            references.append(img.tobytes())

    def make(kind, prompt, generated, **kwargs):
        for file, pixels in zip(
            (kwargs["reference"], kwargs["end_reference"]), references
        ):
            with Image.open(file) as img:
                assert img.tobytes() == pixels
        create_clip(generated, "color=c=green:s=96x64:r=12", 12, 1)
        return {"model": "fixture", "revision": "1"}

    monkeypatch.setattr(shot_repair, "generate_local", make)
    result = shot_repair.generate_candidate(
        output,
        prompt="The same people hand over the cup.",
        aspect="16:9",
        duration=1,
        seed=123,
        reference=tmp_path / "unrelated-project-board.png",
        parent=parent,
        findings=[item("motion", 0, 1), item("motion", 10, 11)],
    )
    assert result["method"] == "conditioned_retake"
    assert result["source_anchor_frames"] == [2, 9] and result["retake_interval"] == [
        0,
        11,
    ]


def test_no_clear_parent_pose_still_preserves_scene_identity():
    findings = [
        item("motion", 0, 11),
        dict(item("contact", 0, 2), severity="major"),
        dict(item("contact", 7, 11), severity="major"),
    ]
    assert shot_repair._identity_anchors(findings, 12, True) == [3, 6]
    assert shot_repair._identity_anchors(findings, 12, False) == [3]


def test_rotated_phone_video_keeps_original_display_orientation(tmp_path):
    fixture = tmp_path / "raw.mp4"
    parent = tmp_path / "phone.mp4"
    repaired = tmp_path / "repaired.mp4"
    create_clip(
        fixture, "testsrc2=s=96x64:r=12,drawbox=c=white:t=fill:enable='eq(n,4)'", 12, 1
    )
    rotation_input, rotation_output = shot_repair._rotation_options(90)
    _ff([*rotation_input, "-i", fixture, "-c", "copy", *rotation_output, parent])
    assert shot_repair._picture(parent)["rotation"] == 90
    shot_repair.generate_candidate(
        repaired,
        prompt="Hold the framing.",
        aspect="9:16",
        duration=1,
        seed=1,
        parent=parent,
        findings=[item("luminance_flash", 4, 4)],
    )
    picture = shot_repair._picture(repaired)
    assert (picture["rotation"], picture["width"], picture["height"]) == (90, 96, 64)
    before = [r for r in decoded_frames(parent) if not r.startswith(b"#")]
    after = [r for r in decoded_frames(repaired) if not r.startswith(b"#")]
    assert [
        i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b
    ] == [4]


def test_interval_retake_includes_last_flagged_frame_after_a_vfr_gap(
    tmp_path, monkeypatch
):
    parent = tmp_path / "parent.mp4"
    candidate = tmp_path / "candidate.mp4"
    _ff(
        [
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=96x64:r=12:d=1",
            "-vf",
            "settb=1/48000,setpts='N*4000+if(gte(N,4),24000,0)'",
            "-fps_mode:v",
            "passthrough",
            "-enc_time_base:v",
            "1:48000",
            "-c:v",
            "libx264",
            "-qp",
            "0",
            parent,
        ]
    )
    monkeypatch.setenv("STUDIO_WAN_METAL_DIR", str(tmp_path))

    def retake(kind, prompt, output, **settings):
        create_clip(output, "color=c=green:s=96x64:r=8", 8, 1)
        return {"model": "fixture", "revision": "1"}

    monkeypatch.setattr(shot_repair, "generate_local", retake)
    shot_repair.generate_candidate(
        candidate,
        prompt="Hold the same pose.",
        aspect="16:9",
        duration=1.5,
        seed=1,
        parent=parent,
        findings=[item("motion", 2, 4)],
    )

    def samples(path):
        data = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                path,
                "-map",
                "0:v:0",
                "-vf",
                "scale=1:1",
                "-fps_mode:v",
                "passthrough",
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "-",
            ]
        )
        return [data[i : i + 3] for i in range(0, len(data), 3)]

    before, after = samples(parent), samples(candidate)
    assert len(before) == len(after) == 12
    assert [i for i, (a, b) in enumerate(zip(before, after)) if a != b] == [2, 3, 4]
    assert (
        shot_repair._picture(parent)["times"]
        == shot_repair._picture(candidate)["times"]
    )
