from pathlib import Path

import pytest

from studio.workers import handoff_tracking as tracking


def cup(left, ident=None):
    row = dict(box=[left, 0.3, left + 0.1, 0.45], score=0.9, source="detector")
    if ident is not None:
        row["id"] = ident
    return row


def test_trajectory_association_survives_detection_order_and_expires():
    tracks = tracking._Trajectory()
    first = [cup(0.1), cup(0.7)]
    tracks.assign(first, 0, 1.7)
    next_seen = [cup(0.73), cup(0.12)]
    tracks.assign(next_seen, 1, 1.7)
    assert [c["id"] for c in next_seen] == [first[1]["id"], first[0]["id"]]
    reacquired = [cup(0.12)]
    tracks.assign(reacquired, 15, 1.7)
    assert reacquired[0]["id"] not in {x["id"] for x in first}


def test_target_selection_requires_localized_hands_and_clear_distinction():
    hands = [{"points": {"wrist": [0.15, 0.36]}}]
    rows = [
        dict(cup_candidates=[cup(0.1, 1), cup(0.7, 2)], hands=hands) for _ in range(8)
    ]
    assert tracking._select_cup(rows, 1.7) == 1
    for row in rows:
        row["cup_candidates"][1] = cup(0.102, 2)
    assert tracking._select_cup(rows, 1.7) is None
    for row in rows:
        row["hands"] = []
    assert tracking._select_cup(rows, 1.7) is None


def test_lost_box_stays_null_and_ambiguous_reentry_stays_unlocalized():
    rows = [
        {"cup_candidates": cs}
        for cs in [[cup(0.1, 7)], [], [cup(0.12, 8)], [cup(0.13, 8), cup(0.135, 12)]]
    ]
    tracking._cup_sequence(rows, 7, 1.7)
    assert rows[1]["cup"] is None
    assert rows[2]["cup"]["id"] == 7 and rows[2]["cup"]["local_detection_id"] == 8
    assert rows[3]["cup"] is None


def test_handoff_without_pinned_weights_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_HANDOFF_TRACKER_MODELS", str(tmp_path))
    config = tracking.tracking_configuration()
    assert not config["available"]
    with pytest.raises(tracking.TrackerUnavailable):
        tracking.track_handoff_video(Path("unopened.mp4"))


def test_overlapping_crops_cannot_create_two_tracks_for_one_hand():
    points = [[0.45, 0.55] for _ in range(21)]
    for offset, index in enumerate((5, 9, 13, 17)):
        points[index] = [0.50, 0.51 + offset * 0.012]
    shifted = [[x + 0.012, y + 0.009] for x, y in points]
    facing_other_way = [[0.96 - x, y] for x, y in points]
    assert tracking._same_hand_mesh(points, shifted, 16 / 9)
    assert not tracking._same_hand_mesh(points, facing_other_way, 16 / 9)
