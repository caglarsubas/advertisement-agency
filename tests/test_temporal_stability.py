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
