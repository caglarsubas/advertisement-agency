import json
import shutil
import subprocess

import pytest
from PIL import Image

from studio.workers import frame_review


@pytest.fixture
def clip(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is required")

    def make(values):
        for i, value in enumerate(values):
            frame = Image.new("RGB", (96, 64), (value,) * 3)
            frame.save(tmp_path / f"{i:03d}.png")
        path = tmp_path / "frames.mkv"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-framerate",
                "8",
                "-i",
                str(tmp_path / "%03d.png"),
                "-c:v",
                "ffv1",
                str(path),
            ],
            check=True,
        )
        return path

    return make


def test_technical_reports_real_flash_and_repeat_run(clip):
    path = clip([50, 51, 240, 53, 54, 54, 54, 54, 54, 54, 60])
    result = frame_review.review_frames(path, mode="technical")
    assert result["frame_count"] == 11
    assert [
        (f["category"], f["start_frame"], f["end_frame"]) for f in result["findings"]
    ] == [("luminance_flash", 2, 2), ("freeze", 5, 9)]
    assert result["mistake_ratio"] == 6 / 11
    assert result["affected_frames"] == 6
    assert not result["visual_reviewed"]
    assert len(result["picture_sha256"]) == 64
    rerun = frame_review.review_frames(path, mode="technical")
    assert rerun["picture_sha256"] == result["picture_sha256"]
    assert rerun["review_signature"] == result["review_signature"]


def test_overlapping_findings_and_uncertain_coverage(clip, monkeypatch):
    path = clip(range(100, 111))
    monkeypatch.setattr(frame_review, "_vision_model", lambda: ("installed", "digest"))
    calls = []

    def request(route, key, endpoint, payload):
        assert endpoint == "/api/chat"
        assert payload["messages"][0]["images"][0]
        calls.append(payload)
        first = len(calls) == 1
        findings = (
            [
                {
                    "category": "contact",
                    "start_frame": 4,
                    "end_frame": 6,
                    "severity": "major",
                    "description": "Fingertips ghost across the cup.",
                },
                {
                    "category": "anatomy",
                    "start_frame": 5,
                    "end_frame": 6,
                    "severity": "critical",
                    "description": "The same two fingers merge.",
                },
            ]
            if first
            else []
        )
        report = {
            "verdict": "defect" if first else "uncertain",
            "observation": "The hand moves behind the cup.",
            "findings": findings,
            "uncertain_frames": [7] if first else [8],
        }
        return {"message": {"content": json.dumps(report)}}

    monkeypatch.setattr(frame_review.connectors, "_request", request)
    alive = []
    result = frame_review.review_frames(
        path, region=(0.1, 0.2, 0.7, 0.8), check_active=lambda: alive.append(True)
    )
    assert len(calls) == 2
    assert len(alive) >= len(calls)
    assert result["affected_frames"] == 3
    assert result["mistake_ratio"] == 3 / 11
    assert result["unassessed_frames"] == 2
    assert result["unassessed_ranges"] == [[7, 8]]
    assert result["model_digest"] == "digest"
    assert result["visual_reviewed"]
    assert len(result["windows"]) == 2


@pytest.mark.parametrize(
    "reply",
    [
        {
            "message": {
                "content": '{"observation":"No movement","findings":[],"uncertain_frames":[10]}'
            }
        },
        {"message": {"content": "incomplete"}},
        {"done_reason": "length", "message": {"content": "{}"}},
    ],
)
def test_visual_failure_cannot_be_reported_as_clean(clip, monkeypatch, reply):
    path = clip([10, 20, 30])
    monkeypatch.setattr(frame_review, "_vision_model", lambda: ("installed", "digest"))
    monkeypatch.setattr(frame_review.connectors, "_request", lambda *args: reply)
    with pytest.raises(ValueError, match="invalid assessment"):
        frame_review.review_frames(path)


def test_temporal_blends_trigger_review_hints_without_scoring_real_motion_as_a_defect():
    def pattern(position):
        return bytes(
            230 if position <= x < position + 24 else 20
            for _y in range(16)
            for x in range(80)
        )

    left, right = pattern(4), pattern(48)
    blend = bytes((a + b) // 2 for a, b in zip(left, right))
    hints = frame_review._blend_hints([left, blend, right], 8)
    assert [(h["category"], h["start_frame"], h["end_frame"]) for h in hints] == [
        ("possible_blended_motion", 1, 1)
    ]
    assert frame_review._blend_hints([left, pattern(26), right], 8) == []
    assert (
        frame_review._blend_hints([bytes([n] * 1000) for n in [20, 100, 200]], 8) == []
    )


def test_contradictory_verdict_becomes_uncertain(clip, monkeypatch):
    path = clip([40, 50, 60])
    monkeypatch.setattr(frame_review, "_vision_model", lambda: ("installed", "digest"))
    result = {
        "verdict": "defect",
        "observation": "Cannot establish a defect.",
        "findings": [],
        "uncertain_frames": [],
    }
    monkeypatch.setattr(
        frame_review.connectors,
        "_request",
        lambda *a: {"message": {"content": json.dumps(result)}},
    )
    review = frame_review.review_frames(path)
    assert review["affected_frames"] == 0
    assert review["unassessed_ranges"] == [[0, 2]]


def test_vfr_uses_presentation_timestamps_and_exact_timing_signature(clip, tmp_path):
    source = clip([40, 50, 50, 70])
    cfr = frame_review.review_frames(source, mode="technical")
    assert "frame_times" not in cfr
    assert cfr["duration_seconds"] == 0.5
    # Give the third frame half a second of screen time, then shift the fourth frame.
    output = tmp_path / "phone-vfr.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(source),
            "-vf",
            "setpts='PTS+if(gte(N,3),0.375/TB,0)'",
            "-fps_mode",
            "passthrough",
            "-c:v",
            "ffv1",
            str(output),
        ],
        check=True,
    )
    review = frame_review.review_frames(output, mode="technical")
    assert review["frame_times"] == [0.0, 0.125, 0.25, 0.75]
    assert review["duration_seconds"] == 0.875
    assert review["picture_sha256"] == cfr["picture_sha256"]
    assert review["timing_signature"] != cfr["timing_signature"]
    assert review["review_signature"] == cfr["review_signature"]
    assert [f["category"] for f in review["findings"]] == ["freeze"]
    assert cfr["findings"] == []


def test_scene_check_preserves_exposure_motion_and_localized_repairs(tmp_path):
    from PIL import ImageDraw, ImageEnhance

    def sequence(kind):
        paths = []
        for i in range(9):
            image = Image.new("RGB", (128, 80), (190, 174, 120))
            draw = ImageDraw.Draw(image)
            draw.rectangle((0, 0, 32, 80), fill=(75, 55, 37))
            draw.rectangle((0, 62, 128, 80), fill=(72, 114, 92))
            x = 46 + 3 * i + (8 if kind == "exposure_motion" else 0)
            draw.ellipse((x, 15, x + 20, 47), fill=(140, 65, 45))
            if kind == "localized" and i in (3, 4):
                draw.rectangle((42, 27, 64, 45), fill=(228, 159, 92))
            if kind == "exposure_motion":
                image = ImageEnhance.Brightness(image).enhance(1.3)
            if kind == "replacement":
                image = Image.new("RGB", image.size, (18, 55, 132))
                draw = ImageDraw.Draw(image)
                draw.rectangle((50, 0, 95, 50), fill=(118, 181, 230))
            path = tmp_path / f"{kind}-{i}.png"
            image.save(path)
            paths.append(path)
        return frame_review._scene_signature(paths)

    original = sequence("original")
    for variant in ("exposure_motion", "localized"):
        assert not frame_review.compare_scene_signatures(original, sequence(variant))[
            "requires_review"
        ]
    replacement = frame_review.compare_scene_signatures(
        original, sequence("replacement")
    )
    assert replacement["requires_review"] and replacement["changed_samples"] == 9
    assert frame_review.compare_scene_signatures(None, original)["requires_review"]


def test_scene_comparison_on_cafe_retakes():
    from pathlib import Path

    # Pinned tile maps from the actual rendered videos allow CI to verify this failure
    # without bundling project video, local model weights, or personal file paths.
    source = Path(__file__).with_name("fixtures") / "cafe-scene-signatures.json"
    fixtures = json.loads(source.read_text())
    original = fixtures["original"]["signature"]
    replacement = frame_review.compare_scene_signatures(
        original, fixtures["wrong_scene"]["signature"]
    )
    localized = frame_review.compare_scene_signatures(
        original, fixtures["localized"]["signature"]
    )
    assert replacement["requires_review"] and replacement["changed_samples"] == 9
    assert not localized["requires_review"] and localized["changed_samples"] == 0


def test_one_malformed_window_preserves_other_evidence_and_marks_only_that_window_uncertain(
    clip, monkeypatch
):
    path = clip(range(100, 111))
    monkeypatch.setattr(frame_review, "_vision_model", lambda: ("installed", "digest"))
    responses = iter(
        [
            {"message": {"content": "incomplete"}},
            {"message": {"content": "incomplete"}},
            {
                "message": {
                    "content": json.dumps(
                        {
                            "verdict": "clear",
                            "observation": "The subject moves continuously.",
                            "findings": [],
                            "uncertain_frames": [],
                        }
                    )
                }
            },
        ]
    )
    monkeypatch.setattr(
        frame_review.connectors, "_request", lambda *args: next(responses)
    )
    result = frame_review.review_frames(path)
    assert result["unassessed_ranges"] == [[0, 7]] and result["frame_count"] == 11
    assert result["windows"][0]["verdict"] == "unassessed"
    assert result["windows"][1]["verdict"] == "clear"


def test_identical_rasters_contradict_motion_and_preserve_static_hand_finding(
    clip, monkeypatch
):
    path = clip([56, 86, 86, 76])
    monkeypatch.setattr(frame_review, "_vision_model", lambda: ("installed", "digest"))

    def request(route, key, endpoint, payload):
        prompt = payload["messages"][0]["content"]
        assert "trace the same palm" in prompt and "1/2" in prompt
        return {
            "message": {
                "content": json.dumps(
                    {
                        "verdict": "defect",
                        "observation": "The hand has several visible issues.",
                        "findings": [
                            {
                                "category": "anatomy",
                                "severity": "critical",
                                "start_frame": 1,
                                "end_frame": 2,
                                "transition_frames": [1, 2],
                                "description": "A fifth digit grows between frames 1 and 2.",
                            },
                            {
                                "category": "anatomy",
                                "severity": "major",
                                "start_frame": 1,
                                "end_frame": 2,
                                "transition_frames": None,
                                "description": "The fourth and fifth fingers appear fused in both frames.",
                            },
                            {
                                "category": "motion",
                                "severity": "major",
                                "start_frame": 3,
                                "end_frame": 3,
                                "transition_frames": [2, 3],
                                "description": "The hand moves abruptly in the third frame.",
                            },
                        ],
                        "uncertain_frames": [],
                    }
                )
            }
        }

    monkeypatch.setattr(frame_review.connectors, "_request", request)
    result = frame_review.review_frames(path)
    assert [f.get("transition_frames") for f in result["findings"]] == [None, [2, 3]]
    assert result["unassessed_ranges"] == [[1, 2]]
    assert result["windows"][0]["verdict"] == "defect"


def test_whole_shot_omission_reaches_repair_with_source_frames(clip, monkeypatch):
    from studio.workers import action_review
    import copy
    import hashlib

    path = clip(range(30, 41))
    instruction = "Show a hand lifting the carton off the shelf."
    monkeypatch.setattr(
        frame_review.family_review,
        "assess_family",
        lambda *args: {"status": "unverified", "findings": []},
    )
    monkeypatch.setattr(frame_review, "_vision_model", lambda: ("vision", "digest"))
    monkeypatch.setattr(
        frame_review,
        "_visual_window",
        lambda *args: frame_review.WindowReport(
            verdict="clear",
            observation="The carton remains on the shelf. The lift is missing.",
            uncertain_frames=[],
            findings=[],
        ),
    )
    reports = []

    def request(route, key, endpoint, payload):
        assert "The lift is missing" in payload["messages"][0]["content"]
        assert payload["messages"][0]["images"][0]
        reports.append(
            payload["format"]["properties"]["event"]["properties"]["frame"]["enum"]
        )
        return {
            "message": {
                "content": json.dumps(
                    dict(
                        action_type="changing",
                        before=dict(
                            frame=0,
                            visibility="shown",
                            observation="A carton rests on a horizontal shelf.",
                        ),
                        event=dict(
                            frame=4,
                            visibility="contradicted",
                            observation="The carton stays on the shelf and there is no hand.",
                        ),
                        after=dict(
                            frame=10,
                            visibility="contradicted",
                            observation="The carton is still supported by the shelf.",
                        ),
                        transitions=[],
                    )
                )
            }
        }

    monkeypatch.setattr(action_review.connectors, "_request", request)
    live = frame_review.review_frames(path, instruction=instruction)
    assert live["action_evidence"]["status"] == "missing"
    assert live["affected_frames"] == 2
    assert [f["start_frame"] for f in live["findings"]] == [4, 10]
    assert (
        live["review_hints"][-1]["start_frame"] == 0
        and live["review_hints"][-1]["end_frame"] == 10
    )
    assert "Retake the full action" in live["review_hints"][-1]["description"]

    # A v4 receipt includes the baseline's original direction, identity and unchanged local windows.
    prior = frame_review.review_frames(path)
    prior.update(
        revision=frame_review.WINDOW_REVISION,
        review_instruction=instruction,
        window_frames=8,
        review_signature=frame_review._signature(
            frame_review.WINDOW_REVISION,
            "visual",
            "vision",
            "digest",
            None,
            instruction,
            False,
        ),
    )
    original = copy.deepcopy(prior)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    replay = frame_review.rescore_saved_review(path, prior, expected_video_sha256=sha)
    assert replay["reused_window_signature"] == original["review_signature"]
    assert replay["revision"] == frame_review.SAVED_ACTION_REVISION
    assert replay["review_signature"] != live["review_signature"]
    assert replay["action_evidence"] == live["action_evidence"]
    assert (
        replay["findings"] == live["findings"]
        and replay["mistake_ratio"] == live["mistake_ratio"]
    )
    assert len(reports) == 2
    assert prior == original
    with pytest.raises(ValueError, match="hash"):
        frame_review.rescore_saved_review(path, prior, expected_video_sha256="0" * 64)
    with pytest.raises(ValueError, match="direction"):
        frame_review.rescore_saved_review(
            path, dict(prior, review_instruction="Altered"), expected_video_sha256=sha
        )
    with pytest.raises(ValueError, match="raster or timeline"):
        frame_review.rescore_saved_review(
            path, dict(prior, picture_sha256="0" * 64), expected_video_sha256=sha
        )


@pytest.mark.parametrize(
    ("event", "action_type", "repeated", "status"),
    [
        ("The required lift is not visible.", "changing", set(), "unverified"),
        (
            "The released hand is not touching the handle.",
            "changing",
            set(),
            "supported",
        ),
        ("The parcel slides across three marks.", "changing", {1, 2}, "unverified"),
        ("The base remains in contact with the shelf.", "stable", {1, 2}, "supported"),
    ],
)
def test_whole_shot_cannot_clear_denied_or_frozen_action_but_static_cues_can_pass(
    tmp_path, monkeypatch, event, action_type, repeated, status
):
    from studio.workers import action_review

    frames = []
    for i in range(3):
        path = tmp_path / f"f{i}.jpg"
        Image.new("RGB", (32, 24), (80, 80, 80)).save(path)
        frames.append(path)
    observations = {
        phase: dict(frame=i, visibility="shown", observation=note)
        for i, (phase, note) in enumerate(
            zip(
                ("before", "event", "after"),
                ("The target is visible.", event, "The target is on the surface."),
            )
        )
    }
    response = dict(
        action_type=action_type,
        **observations,
        transitions=[
            dict(
                classification="ordinary_motion",
                category="motion",
                earlier_frame=0,
                later_frame=1,
                description="The camera pans past the parcel.",
            )
        ],
    )
    monkeypatch.setattr(
        action_review.connectors,
        "_request",
        lambda *a: {"message": {"content": json.dumps(response)}},
    )
    evidence = action_review.assess_action(
        frames, "Observe the action.", [], "model", repeated
    )
    assert evidence["status"] == status and evidence["findings"] == []
    if event.startswith("The required"):
        assert evidence["observations"][1]["conflicting_claim"]


def test_whole_shot_transition_pairs_and_unreadable_evidence_are_separate(
    tmp_path, monkeypatch
):
    from studio.workers import action_review

    frames = []
    for i in range(3):
        path = tmp_path / f"f{i}.jpg"
        Image.new("RGB", (32, 24), (80 + i * 10, 80, 80)).save(path)
        frames.append(path)
    observations = {
        phase: dict(
            frame=i, visibility="unreadable", observation="The grasp is behind the box."
        )
        for i, phase in enumerate(("before", "event", "after"))
    }
    transition = dict(
        classification="physical_violation",
        category="object_continuity",
        earlier_frame=1,
        later_frame=2,
        description="The parcel loses opacity in free space.",
    )
    response = dict(action_type="changing", **observations, transitions=[transition])
    monkeypatch.setattr(
        action_review.connectors,
        "_request",
        lambda *a: {"message": {"content": json.dumps(response)}},
    )
    evidence = action_review.assess_action(
        frames, "Watch the transfer.", [], "model", set()
    )
    merged = action_review.merge_action(
        dict(frame_count=3, findings=[], review_hints=[], unassessed_ranges=[]),
        evidence,
    )
    assert evidence["status"] == "unverified"
    assert [(f["start_frame"], f["evidence_frames"]) for f in merged["findings"]] == [
        (2, [1, 2])
    ]
    assert merged["unassessed_frames"] == 3 and merged["affected_frames"] == 1
    assert merged["review_hints"][-1]["origin"] == "shot_action_review"
    transition["later_frame"] = 10
    bad = action_review.assess_action(frames, "Watch the transfer.", [], "model", set())
    assert bad["status"] == "unverified" and bad["error"] and not bad["findings"]


def test_provisioned_cup_review_uses_native_tracker_and_retains_general_evidence(
    clip, monkeypatch
):
    path = clip(range(30, 38))
    monkeypatch.setenv("STUDIO_TRACK_CUP_HANDOFF", "1")
    monkeypatch.setattr(
        frame_review.family_review,
        "assess_family",
        lambda *args: {"status": "unverified", "findings": []},
    )
    monkeypatch.setattr(frame_review, "_vision_model", lambda: ("vision", "weights"))
    monkeypatch.setattr(
        frame_review,
        "_visual_window",
        lambda *args: frame_review.WindowReport(
            verdict="clear",
            observation="The camera is steady.",
            uncertain_frames=[],
            findings=[],
        ),
    )
    monkeypatch.setattr(
        frame_review,
        "assess_action",
        lambda *args: dict(status="supported", findings=[]),
    )
    visits = []

    def tracked(source, *, check_active=None):
        visits.append(source)
        return dict(
            status="contradicted",
            revision="event-fixture",
            direction="Show the receiver opening a grip.",
            tracks={"frame_count": 8, "configuration": {"model": "fixture"}},
            findings=[
                dict(
                    category="action",
                    severity="major",
                    start_frame=1,
                    end_frame=4,
                    evidence_frames=[1, 4],
                    description="Grip formation is absent.",
                )
            ],
        )

    monkeypatch.setattr(frame_review.tracked_review, "review_tracked_handoff", tracked)
    result = frame_review.review_frames(
        path, instruction="A barista passes a cup to a customer.", review_handoff=True
    )
    assert visits == [path]
    assert result["action_evidence"]["status"] == "supported"
    assert result["handoff_evidence"]["status"] == "contradicted"
    assert result["affected_frames"] == 2
    assert result["review_hints"][-1]["origin"] == "tracked_handoff"
