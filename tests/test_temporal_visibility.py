import json

from PIL import Image, ImageDraw
import pytest

from studio.workers import temporal_visibility as visibility


def make_frames(tmp_path, *, fade=False, shift=False):
    paths = []
    for n in range(6):
        image = Image.new("RGB", (128, 72), (130, 104, 80))
        draw = ImageDraw.Draw(image)
        dx = 9 if shift and n >= 3 else 0
        box = (48 + dx, 25, 61 + dx, 38)
        draw.ellipse(
            box,
            outline=(47, 53, 115),
            width=2,
            fill=(130, 104, 80) if fade and n >= 3 else (47, 53, 115),
        )
        path = tmp_path / f"{n}.png"
        image.save(path)
        paths.append(path)
    return paths


@pytest.mark.parametrize(
    "event,occlusion,scored",
    [
        ("interior_becomes_background", "absent", True),
        ("interior_becomes_background", "unclear", False),
        ("ordinary_change", "absent", False),
    ],
)
def test_contrast_loss_requires_visible_continuity(
    tmp_path, monkeypatch, event, occlusion, scored
):
    paths = make_frames(tmp_path, fade=True)
    observation = dict(
        before="A blue solid circular object.",
        after="A thin circular blue rim remains.",
        same_outline_visible=True,
        intervening_surface_or_cut=occlusion,
        event=event,
    )
    monkeypatch.setattr(
        visibility.connectors,
        "_request",
        lambda *a: {"message": {"content": json.dumps(observation)}},
    )
    result = visibility.assess_visibility(paths, [n / 24 for n in range(6)], "model")
    assert [p["frames"] for p in result["candidates"]] == [[1, 2, 3, 4]]
    assert bool(result["findings"]) is scored
    if scored:
        assert result["findings"][0]["evidence_frames"] == [2, 3, 4]
        assert (
            result["findings"][0]["start_frame"]
            == result["findings"][0]["end_frame"]
            == 3
        )


@pytest.mark.parametrize("shift", [True, False])
def test_still_or_translated_foreground_does_not_trigger(tmp_path, shift):
    paths = make_frames(tmp_path, shift=shift)
    assert visibility._changes(paths, [n / 24 for n in range(6)]) == []
