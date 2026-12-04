import json

import pytest
from PIL import Image

from studio.workers import grip_review


def clip(tmp_path, count=8):
    frames = []
    for n in range(count):
        path = tmp_path / f"{n}.png"
        Image.new("RGB", (64, 64), color=(n, 10, 80)).save(path)
        frames.append(path)
    return frames, [n / 20 for n in range(count)]


def observations(stages, giver_releases=4):
    return [
        dict(
            frame=n,
            receiver=r,
            giver="still_supporting" if n < giver_releases else "separated",
            travel="moves_with_receiver" if n > giver_releases else "unresolved",
            observation=f"Observed the hand and the cup wall in frame {n}.",
        )
        for n, r in enumerate(stages)
    ]


def reviewer(monkeypatch, rows):
    index = iter(rows)

    def request(route, key, endpoint, payload):
        assert route.id == "ollama" and endpoint == "/api/chat"
        assert payload["messages"][0]["images"]
        return {"message": {"content": json.dumps(next(index, rows[-1]))}}

    monkeypatch.setattr(grip_review.connectors, "_request", request)


def test_observed_grasp_requires_open_then_close_before_release(tmp_path, monkeypatch):
    frames, times = clip(tmp_path)
    rows = observations(
        ["open_before_contact", "closing_around_object"] + ["opposed_contacts"] * 6
    )
    reviewer(monkeypatch, rows)
    result = grip_review.assess_handoff(frames, times, model="local")
    assert result["status"] == "supported" and not result["direction"]
    assert result["checks"]["grip_topology"]["frames"] == [0, 1, 2]
    assert result["checks"]["shared_support"]["frames"] == [3, 4]
    assert result["checks"]["solo_carry"]["frames"] == [4, 7]


@pytest.mark.parametrize(
    ("pose", "status"),
    [
        ("fist_beside_object", "contradicted"),
        ("opposed_contacts", "unverified"),  # Partial shot begins mid-grip.
        ("unresolved", "unverified"),  # Occlusion gives no evidence of absence.
    ],
)
def test_solo_lift_and_giver_gap_cannot_substitute_for_grip(
    tmp_path, monkeypatch, pose, status
):
    frames, times = clip(tmp_path)
    reviewer(monkeypatch, observations([pose] * 8))
    result = grip_review.assess_handoff(frames, times, model="local")
    assert result["status"] == status and result["direction"]
    assert result["checks"]["grip_topology"]["status"] == status


def test_missing_panel_and_invalid_timing_are_unverified(tmp_path, monkeypatch):
    frames, times = clip(tmp_path)
    reviewer(monkeypatch, observations(["opposed_contacts"] * 7))
    result = grip_review.assess_handoff(frames, times, model="local")
    assert result["status"] == "unverified" and "labels" in result["details"]
    assert (
        grip_review.assess_handoff(frames, [0.0] * 8, model="local")["status"]
        == "unverified"
    )


def test_sparse_observations_cannot_claim_the_transfer():
    stages = ["open_before_contact", "closing_around_object"] + ["opposed_contacts"] * 6
    rows = [grip_review.Pose(**r) for r in observations(stages)]
    del rows[3]
    checks = grip_review._grade(rows, [n / 20 for n in range(8)])
    assert checks["shared_support"]["status"] == "unverified"


def test_refines_release_and_renders_conflicting_pixels_uncertain(
    tmp_path, monkeypatch
):
    frames, times = clip(tmp_path, 24)
    rows = observations(
        ["open_before_contact"] * 3
        + ["closing_around_object"] * 2
        + ["opposed_contacts"] * 19,
        giver_releases=12,
    )
    passes = []

    def observe(frames, times, indices, *args):
        passes.append(indices)
        result = [grip_review.Pose(**rows[n]) for n in indices]
        if len(passes) > 1:
            result[0].giver = "unresolved"
        return result

    monkeypatch.setattr(grip_review, "_observe", observe)
    result = grip_review.assess_handoff(frames, times, model="local")
    assert len(passes) > 1
    assert set(result["sampled_frames"]) > set(passes[0])
    assert result["checks"]["shared_support"]["status"] == "unverified"


def test_separate_grasp_events_do_not_satisfy_one_handoff():
    # An earlier solo lift cannot prove the object stays supported after the release.
    rows = observations(["opposed_contacts"] * 8, giver_releases=0)
    rows.extend(
        [
            dict(
                frame=n,
                receiver=r,
                giver="still_supporting" if n < 11 else "separated",
                travel="unresolved",
                observation=f"Second interaction at frame {n}.",
            )
            for n, r in enumerate(
                [
                    "open_before_contact",
                    "closing_around_object",
                    "opposed_contacts",
                    "opposed_contacts",
                ],
                8,
            )
        ]
    )
    checks = grip_review._grade(
        [grip_review.Pose(**r) for r in rows], [n / 20 for n in range(12)]
    )
    assert (
        checks["grip_topology"]["status"]
        == checks["shared_support"]["status"]
        == "supported"
    )
    assert checks["solo_carry"]["status"] == "unverified"


def test_grip_lost_between_establishment_and_carry_breaks_the_chain():
    poses = observations(
        [
            "open_before_contact",
            "closing_around_object",
            "opposed_contacts",
            "clear_of_object",
            "opposed_contacts",
            "opposed_contacts",
            "opposed_contacts",
            "opposed_contacts",
            "opposed_contacts",
            "opposed_contacts",
        ],
        giver_releases=5,
    )
    checks = grip_review._grade(
        [grip_review.Pose(**r) for r in poses], [n / 20 for n in range(10)]
    )
    assert checks["shared_support"]["status"] == "unverified"


def test_cancellation_stops_between_local_model_calls(tmp_path, monkeypatch):
    frames, times = clip(tmp_path)
    rows = iter(observations(["opposed_contacts"] * 8))
    calls = []

    def request(*args):
        pose = next(rows)
        calls.append(pose["frame"])
        return {"message": {"content": json.dumps(pose)}}

    monkeypatch.setattr(grip_review.connectors, "_request", request)

    def check_active():
        if calls:
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        grip_review.assess_handoff(
            frames, times, model="local", check_active=check_active
        )
    assert calls == [0]


@pytest.mark.parametrize(
    "response", [[], {"done_reason": "length"}, {"message": {"content": "{}"}}]
)
def test_unusable_model_evidence_prevents_a_positive_verdict(
    tmp_path, monkeypatch, response
):
    frames, times = clip(tmp_path)
    monkeypatch.setattr(grip_review.connectors, "_request", lambda *args: response)
    result = grip_review.assess_handoff(frames, times, model="local")
    assert result["status"] == "unverified" and result["details"]
    assert not any(c["frames"] for c in result["checks"].values())


@pytest.mark.parametrize("support", ["supports_base", "hooked_rim_or_handle"])
def test_visible_base_or_hook_can_establish_support_without_encircling_the_object(
    support,
):
    rows = observations(["open_before_contact", support] + [support] * 6)
    result = grip_review._grade(
        [grip_review.Pose(**row) for row in rows], [n / 20 for n in range(8)]
    )
    assert all(check["status"] == "supported" for check in result.values())
