import pytest
from PIL import Image, ImageDraw

from studio.workers.temporal_stability import temporal_findings


def frame(cup_x=50, level=96):
    image = Image.new("L", (128, 72), level)
    draw = ImageDraw.Draw(image)
    draw.rectangle((cup_x, 28, cup_x + 14, 44), fill=level + 80)
    return image


def intervals(frames, times=None):
    events = temporal_findings(frames, 32, times)
    assert all(
        f["severity"] == "major" and f["detector"] == "temporal_stability"
        for f in events
    )
    return [(f["category"], f["start_frame"], f["end_frame"]) for f in events]


def test_subtle_single_frame_exposure_pulse():
    assert intervals([frame(level=v) for v in [97, 96, 81, 97, 98]]) == [
        ("luminance_flash", 2, 2)
    ]


def test_returning_cup_and_separate_exposure_pulse():
    frames = [frame(x) for x in [50, 50, 50, 80, 80, 50, 50]]
    frames.extend([frame(level=v) for v in [96, 76, 96, 96]])
    assert intervals(frames) == [("temporal_jump", 3, 4), ("luminance_flash", 8, 8)]


def test_clipped_full_frame_flash_counts_once():
    frames = [frame(x) for x in range(50, 57)]
    frames[3] = Image.new("L", frames[3].size, 255)
    assert intervals(frames) == [("luminance_flash", 3, 3)]


@pytest.mark.parametrize(
    "xs,levels",
    [
        ([50, 51, 52, 53, 54, 55, 56], [96] * 7),  # Continuous travel.
        ([50, 50, 50, 90, 90, 90, 90], [96] * 7),  # Ordinary cut to a new pose.
        ([50] * 7, [50, 60, 70, 80, 90, 100, 110]),  # Ramp in exposure.
    ],
)
def test_stable_motion_cut_and_fade(xs, levels):
    assert intervals([frame(x, level) for x, level in zip(xs, levels)]) == []


def test_use_display_duration_to_distinguish_vfr_held_pose_from_insert():
    frames = [frame(x) for x in [50, 50, 85, 85, 50, 50]]
    assert intervals(frames) == [("temporal_jump", 2, 3)]
    assert intervals(frames, [0, 0.03, 0.06, 0.09, 0.6, 0.63]) == []


def endpoint_sequence(target, strengths):
    # A high-contrast set with visible spatial structure on both sides of a midtone.
    source = Image.linear_gradient("L").resize((128, 72))
    overlay = Image.new("L", source.size, target)
    return [source] * 7 + [
        Image.blend(source, overlay, strength) for strength in strengths
    ]


def test_partial_multistep_dissolve_at_endpoint_is_queued_for_editorial_review():
    from studio.workers.temporal_stability import endpoint_contrast_hint

    frames = endpoint_sequence(104, [0.19, 0.30, 0.40, 0.45])
    hint = endpoint_contrast_hint(frames, 32)
    assert (hint["category"], hint["start_frame"], hint["end_frame"]) == (
        "endpoint_contrast_drift",
        7,
        10,
    )
    assert temporal_findings(frames, 32) == []


@pytest.mark.parametrize(
    "target,strengths",
    [
        (0, [0.2, 0.3, 0.4, 0.5]),
        (255, [0.2, 0.3, 0.4, 0.5]),  # Partial exposure fades.
        (104, [0.2, 0.4, 0.6, 0.8, 1]),  # Completed fade to solid gray.
        (104, [0.45] * 4),  # A single grade change doesn't establish a dissolve.
        (104, [i / 42 for i in range(20)]),  # Gradual, established transition.
    ],
)
def test_standard_fades_and_single_cut_are_not_endpoint_alerts(target, strengths):
    from studio.workers.temporal_stability import endpoint_contrast_hint

    assert endpoint_contrast_hint(endpoint_sequence(target, strengths), 32) is None


def test_technical_review_keeps_ambiguous_endpoint_separate_from_defect_ratio(tmp_path):
    import subprocess
    from studio.workers.frame_review import review_frames

    frames = endpoint_sequence(104, [0.19, 0.30, 0.40, 0.45])
    path = tmp_path / "ending.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pixel_format",
            "gray",
            "-video_size",
            "128x72",
            "-framerate",
            "32",
            "-i",
            "pipe:0",
            "-c:v",
            "ffv1",
            str(path),
        ],
        input=b"".join(f.tobytes() for f in frames),
        check=True,
    )
    review = review_frames(path, mode="technical")
    assert review["mistake_ratio"] == 0
    assert review["unassessed_ranges"] == [[7, 10]]
    assert [h["category"] for h in review["review_hints"]] == [
        "endpoint_contrast_drift"
    ]
