import copy

from studio.workers.handoff_events import assess_transfer


def _transfer(*, already_holding=False, move=True, lose_giver=False):
    frames = []
    for n in range(30):
        x = 0.44 + (0.004 * (n - 15) if n > 15 and move else 0)
        cup = {"id": 5, "box": [x, 0.40, x + 0.1, 0.60], "source": "detector"}
        recv_x = x if already_holding or n >= 9 else x - 0.21
        giver_x = x if n < 16 else x + 0.22
        hands = []
        for ident, person, px in [(7, 2, recv_x), (3, 1, giver_x)]:
            if lose_giver and ident == 3 and n >= 16:
                continue
            mesh = [[px, 0.51] for _ in range(21)]
            for i, dx in ((4, 0.01), (8, 0.082), (12, 0.08), (16, 0.065), (20, 0.06)):
                mesh[i] = [px + dx, 0.48 if i == 4 else 0.50 + i * 0.002]
            hands.append(
                {
                    "id": ident,
                    "person_id": person,
                    "wrist": mesh[0],
                    "landmarks": mesh,
                    "source": "landmarks",
                }
            )
        frames.append({"frame": n, "time_seconds": n / 30, "cup": cup, "hands": hands})
    return dict(width=100, height=100, fps=30, frames=frames)


def test_ordered_visible_transfer():
    tracked = _transfer()
    evidence = assess_transfer(tracked)
    assert evidence["status"] == "supported"
    assert evidence["identities"] == {"cup": 5, "giver_hand": 3, "receiver_hand": 7}
    assert (
        evidence["phases"]["approach"]
        < evidence["phases"]["last_shared"]
        < evidence["phases"]["carry"]
    )
    # Swapping detector IDs cannot determine who receives the object.
    for row in tracked["frames"]:
        for hand in row["hands"]:
            hand["id"] = -hand["id"]
    assert assess_transfer(tracked)["status"] == "supported"


def test_begins_with_shared_grip_omits_approach():
    e = assess_transfer(_transfer(already_holding=True))
    assert e["status"] == "contradicted" and e["findings"][0]["start_frame"] == 0
    assert e["checks"]["solo_carry"]["status"] == "supported"


def test_occlusion_or_stationary_cup_does_not_prove_solo_carry():
    assert assess_transfer(_transfer(lose_giver=True))["status"] == "unverified"
    assert assess_transfer(_transfer(move=False))["status"] == "unverified"


def test_no_hands_requires_independent_readable_composition_and_single_hand():
    tracks = _transfer()
    for row in tracks["frames"]:
        row["hands"] = []
    assert assess_transfer(tracks)["status"] == "unverified"
    witnesses = {
        "windows": [
            {
                "composition": "isolated_body_part_or_object",
                "working_hands": "one_visible",
                "frames": [i, i + 2, i + 4],
            }
            for i in (0, 9, 21)
        ]
    }
    assert assess_transfer(tracks, composition=witnesses)["status"] == "contradicted"
    closeup = copy.deepcopy(witnesses)
    closeup["windows"][1]["working_hands"] = "two_or_more"
    assert assess_transfer(tracks, composition=closeup)["status"] == "unverified"


def test_closed_hand_on_one_side_cannot_earn_opposing_contact_from_vertical_spread():
    tracks = _transfer(already_holding=True)
    for row in tracks["frames"]:
        left = row["cup"]["box"][0]
        receiver = next(hand for hand in row["hands"] if hand["id"] == 7)
        for i in (4, 8, 12, 16, 20):
            receiver["landmarks"][i] = [left + 0.025, 0.43 + i * 0.005]
    result = assess_transfer(tracks)
    assert result["status"] == "contradicted"
    assert result["checks"]["grip_topology"]["status"] == "contradicted"
    assert result["checks"]["solo_carry"]["status"] == "unverified"
    assert result["phases"]["compact_frames"] == result["phases"]["evaluated_frames"]


def test_prediction_alone_cannot_establish_grip():
    tracks = _transfer()
    for row in tracks["frames"]:
        row["cup"]["source"] = "prediction"
    assert assess_transfer(tracks)["status"] == "unverified"
