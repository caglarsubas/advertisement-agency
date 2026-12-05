"""Temporal evidence for a visible hand-to-hand transfer of one identified cup."""

import math
from collections import defaultdict
from itertools import permutations

REVISION = "tracked-cup-events-v1"
_CHECKS = {
    "grip_topology": "The receiving hand must approach, then form a visible grip on the cup.",
    "shared_support": "Both distinct hands must meet the same cup before the giver withdraws.",
    "solo_carry": "The receiver must continue holding the moving cup after a visible gap from the giver.",
}


def _check(status, description, frames=()):
    return {"status": status, "description": description, "frames": list(frames)}


def _contact(hand, cup):
    """Express digit locations in units of this cup's visible width and height."""
    left, top, right, bottom = cup["box"]
    if right <= left or bottom <= top:
        return None
    pts = dict(hand.get("points") or {})
    lm = hand.get("landmarks") or []
    if len(lm) == 21:
        for name, i in (
            ("thumb_tip", 4),
            ("index_tip", 8),
            ("middle_tip", 12),
            ("ring_tip", 16),
            ("pinky_tip", 20),
        ):
            pts[name] = lm[i][:2]
    digits = {}
    for name, p in pts.items():
        if name.endswith("_tip") and p is not None and len(p) >= 2:
            xy = ((p[0] - left) / (right - left), (p[1] - top) / (bottom - top))
            gap = math.hypot(max(0, -xy[0], xy[0] - 1), max(0, -xy[1], xy[1] - 1))
            digits[name] = (xy, gap)
    if len(digits) < 2:
        return None
    near = [p for p, d in digits.values() if d <= 0.18]
    thumb = digits.get("thumb_tip")
    fingers = [
        xy for name, (xy, gap) in digits.items() if name != "thumb_tip" and gap <= 0.18
    ]
    opposed = bool(
        thumb
        and thumb[1] <= 0.18
        and any(
            min(thumb[0][0], finger[0]) <= 1 / 3
            and max(thumb[0][0], finger[0]) >= 2 / 3
            for finger in fingers
        )
    )
    beneath = bool(
        near and any(0.85 <= p[1] <= 1.18 and 0.1 <= p[0] <= 0.9 for p in near)
    )
    # A narrow aperture can legitimately cradle the cup from below. Withhold
    # the closed-side diagnosis when the palm projects under the cup base.
    under_base = (
        any(
            left + 0.2 * (right - left) <= lm[i][0] <= right - 0.2 * (right - left)
            and bottom - 0.02 * (bottom - top)
            <= lm[i][1]
            <= bottom + 0.18 * (bottom - top)
            for i in (0, 5, 9, 13, 17)
        )
        if len(lm) == 21
        else False
    )
    gap = min(d for xy, d in digits.values())
    thumb_index_span = None
    if thumb and "index_tip" in digits:
        thumb_index_span = math.dist(thumb[0], digits["index_tip"][0])
    return dict(
        near=len(near) >= 2 or (beneath and len(lm) == 21),
        grip=len(lm) == 21 and opposed,
        clear=gap >= 0.35,
        gap=round(gap, 3),
        compact=bool(
            len(lm) == 21
            and len(near) >= 2
            and thumb_index_span is not None
            and thumb_index_span <= 0.35
            and not opposed
            and not under_base
        ),
        mesh=len(lm) == 21,
        thumb_index_span=thumb_index_span,
        wrist=hand.get("wrist"),
        width=right - left,
        cx=(left + right) / 2,
        cy=(top + bottom) / 2,
    )


def _trial(records, fps, width, height):
    """Look for an approach, shared contact, then continuous separated carry for this pair."""

    def time(k):
        return records[k]["time"]

    # Persistence prevents a one-frame detector flicker from creating an event.
    def episodes(predicate, min_seconds):
        result = []
        run = []
        for i, item in enumerate(records):
            if predicate(item) and (
                not run or item["frame"] == records[run[-1]]["frame"] + 1
            ):
                run.append(i)
            else:
                if run and time(run[-1]) - time(run[0]) + 1 / fps >= min_seconds:
                    result.append(run)
                run = [i] if predicate(item) else []
        if run and time(run[-1]) - time(run[0]) + 1 / fps >= min_seconds:
            result.append(run)
        return result

    contacts = episodes(lambda x: x["receiver"]["grip"] and x["giver"]["near"], 0.07)
    carries = episodes(
        lambda x: (
            x["receiver"]["mesh"] and x["receiver"]["near"] and x["giver"]["clear"]
        ),
        0.15,
    )
    approaches = episodes(
        lambda x: (
            x["receiver"]["clear"]
            and x["receiver"]["mesh"]
            and (x["receiver"]["thumb_index_span"] or 0) >= 0.30
            and x["giver"]["near"]
        ),
        0.06,
    )
    for solo in carries:
        first = next((i for i in solo if records[i]["receiver"]["grip"]), None)
        if first is None:
            continue
        shared = [
            c for c in contacts if c[-1] < first and time(first) - time(c[-1]) <= 0.50
        ]
        if not shared:
            continue
        last_shared = shared[-1][-1]
        opening = [
            a
            for a in approaches
            if a[-1] < last_shared and time(last_shared) - time(a[-1]) <= 2.5
        ]
        for end in solo[1:]:
            if end <= first or time(end) - time(first) + 1 / fps < 0.15:
                continue
            samples = records[first : end + 1]
            # Carry can briefly hide the thumb behind the cup; retain measured
            # mesh contact throughout and require opposite-flank evidence at both
            # ends and on at least half of the intervening native frames.
            if (
                not records[end]["receiver"]["grip"]
                or sum(r["receiver"]["grip"] for r in samples) < len(samples) / 2
            ):
                continue
            a, b = records[first]["receiver"], records[end]["receiver"]
            w = 0.5 * (a["width"] + b["width"])
            dx, dy = b["cx"] - a["cx"], (b["cy"] - a["cy"]) * height / width
            if math.hypot(dx, dy) < 0.22 * w:
                continue
            if a["wrist"] is None or b["wrist"] is None:
                continue
            slip = math.hypot(
                (b["wrist"][0] - a["wrist"][0]) - dx,
                (b["wrist"][1] - a["wrist"][1]) * height / width - dy,
            )
            if slip > 0.65 * w:
                continue
            # Refuse chains with a prolonged blind interval inside the transfer.
            hold = opening[-1][-1] if opening else last_shared
            if any(
                records[j]["time"] - records[j - 1]["time"] > 0.30
                for j in range(hold + 1, end + 1)
            ):
                continue
            start_shared = next(
                (c[0] for c in shared if not opening or c[0] > opening[-1][-1]),
                last_shared,
            )
            if any(
                records[i]["receiver"]["clear"] for i in range(start_shared, end + 1)
            ):
                continue
            return dict(
                approach=records[opening[-1][-1]]["frame"] if opening else None,
                contact=records[start_shared]["frame"],
                last_shared=records[last_shared]["frame"],
                clear=records[first]["frame"],
                carry=records[end]["frame"],
            )
    return None


def _closed_through_release(pairs, traces, first_frame, start_time, fps, aspect):
    """Witness an already-narrow hand taking the same moving cup past a different hand."""
    for (cup_id, giver_id, receiver_id), records in pairs.items():
        track = traces[cup_id, receiver_id]
        if first_frame not in track or not track[first_frame]["compact"]:
            continue
        for index, row in enumerate(records):
            if not (
                row["giver"]["near"]
                and row["giver"]["mesh"]
                and row["receiver"]["compact"]
            ):
                continue
            shared = row["frame"]
            if row["time"] - start_time < 0.20:
                continue
            solo = []
            for later in records[index + 1 :]:
                if later["time"] - row["time"] > 1.0:
                    break
                term = later["receiver"]
                if (
                    later["giver"]["mesh"]
                    and later["giver"]["near"]
                    and term["compact"]
                ):
                    # A later measured shared contact supersedes this proposed release.
                    break
                if not (later["giver"]["clear"] and term["compact"]):
                    solo = []
                    continue
                if solo and later["frame"] != solo[-1]["frame"] + 1:
                    solo = []
                solo.append(later)
                if (later["time"] - solo[0]["time"] + 1 / fps) < 0.15:
                    continue
                first = solo[0]["receiver"]
                width = (first["width"] + term["width"]) / 2
                dx, dy = term["cx"] - first["cx"], (term["cy"] - first["cy"]) * aspect
                if (
                    math.hypot(dx, dy) < 0.22 * width
                    or not first["wrist"]
                    or not term["wrist"]
                ):
                    continue
                slip = math.hypot(
                    term["wrist"][0] - first["wrist"][0] - dx,
                    (term["wrist"][1] - first["wrist"][1]) * aspect - dy,
                )
                if slip > 0.65 * width:
                    continue
                # Demand dense affirmative observations of compact contact spanning
                # the performance. A detector flicker cannot supply an opening reach.
                stop = later["frame"]
                compact = sum(
                    v["compact"] for n, v in track.items() if first_frame <= n <= stop
                )
                if compact < 0.85 * (stop - first_frame + 1):
                    continue
                if any(v["grip"] for n, v in track.items() if first_frame <= n <= stop):
                    continue
                after = [r for r in records[index + 1 :] if r["frame"] <= stop]
                clear = next(
                    (
                        a["frame"]
                        for a, b in zip(after, after[1:])
                        if b["frame"] == a["frame"] + 1
                        and a["giver"]["clear"]
                        and b["giver"]["clear"]
                    ),
                    solo[0]["frame"],
                )
                return (
                    (cup_id, giver_id, receiver_id),
                    dict(
                        opening=first_frame,
                        last_shared=shared,
                        clear=clear,
                        carry_start=solo[0]["frame"],
                        carry=stop,
                        compact_frames=compact,
                        evaluated_frames=stop - first_frame + 1,
                    ),
                )
    return None


def assess_transfer(tracks, *, composition=None):
    rows = tracks["frames"]
    width, height = tracks["width"], tracks["height"]
    fps = (
        float(
            tracks.get("fps")
            or (len(rows) - 1) / (rows[-1]["time_seconds"] - rows[0]["time_seconds"])
        )
        if len(rows) > 1
        else 1.0
    )
    pairs = defaultdict(list)
    traces = defaultdict(dict)
    for row in rows:
        cup = row.get("cup")
        if not cup or cup.get("source") not in (None, "detector"):
            continue
        hands = [
            (h, contact)
            for h in row["hands"]
            if h.get("person_id") is not None
            and h.get("source") in {"pose", "landmarks"}
            and (contact := _contact(h, cup)) is not None
        ]
        for hand, contact in hands:
            traces[cup["id"], hand["id"]][row["frame"]] = contact
        for (giver, g), (receiver, r) in permutations(hands, 2):
            if giver["person_id"] == receiver["person_id"]:
                continue
            key = (cup["id"], giver["id"], receiver["id"])
            pairs[key].append(
                dict(frame=row["frame"], time=row["time_seconds"], giver=g, receiver=r)
            )
    checks = {k: _check("unverified", v) for k, v in _CHECKS.items()}
    status, desc = (
        "unverified",
        "The tracks do not establish the requested grip, release and solo carry.",
    )
    events = {}
    identities = {}
    outcomes = []
    for ids, records in pairs.items():
        phases = _trial(records, fps, width, height)
        if phases:
            outcomes.append(
                (phases["approach"] is not None, len(records), ids, records, phases)
            )
    if outcomes:
        _, __, ids, records, events = max(outcomes, key=lambda x: x[:2])
        identities = dict(cup=ids[0], giver_hand=ids[1], receiver_hand=ids[2])
        checks["shared_support"] = _check(
            "supported",
            "Both identified working hands meet the cup before the giver separates.",
            [events["contact"], events["last_shared"], events["clear"]],
        )
        checks["solo_carry"] = _check(
            "supported",
            "The cup moves with the receiver's hand while the giver's digits remain separated.",
            [events["clear"], events["carry"]],
        )
        if events["approach"] is not None:
            checks["grip_topology"] = _check(
                "supported",
                "A separated receiving hand approaches and its visible digits span the cup while the giver is still in contact.",
                [events["approach"], events["contact"]],
            )
            status, desc = (
                "supported",
                "Visible approach and grip, shared contact, giver withdrawal and receiver-only carry occur in order.",
            )
        else:
            # A cropped opening differs from a positively observed hand that already holds the cup.
            early = [r for r in records if r["time"] - rows[0]["time_seconds"] < 0.20]
            if (
                len(early) >= 2
                and early[0]["frame"] <= 1
                and all(r["receiver"]["grip"] and r["giver"]["near"] for r in early)
            ):
                status = "contradicted"
                desc = "The shot opens with both hands already at the cup. The receiving digits remain against it before giver release, so the requested approach and grip formation are omitted."
                checks["grip_topology"] = _check(
                    status,
                    desc,
                    [early[0]["frame"], early[-1]["frame"], events["last_shared"]],
                )
    if status == "unverified" and rows:
        closed = _closed_through_release(
            pairs,
            traces,
            rows[0]["frame"],
            rows[0]["time_seconds"],
            fps,
            height / width,
        )
        if closed:
            ids, events = closed
            identities = dict(cup=ids[0], giver_hand=ids[1], receiver_hand=ids[2])
            status = "contradicted"
            desc = (
                "The receiver is already against the cup in the opening frame. The projected thumb–index aperture "
                "stays narrow on the same side of the cup through the giver's withdrawal. The shot omits a visible opening and wrap."
            )
            checks["grip_topology"] = _check(
                status,
                desc,
                [events["opening"], events["last_shared"], events["carry"]],
            )
            checks["shared_support"] = _check(
                "unverified",
                "Both hands approach the cup; the receiver's supporting contact cannot be established from the visible digits.",
                [events["last_shared"], events["clear"]],
            )
            checks["solo_carry"] = _check(
                "unverified",
                "The cup moves with the receiver as the giver separates; the source of support remains unresolved.",
                [events["clear"], events["carry"]],
            )
    # A missing detection can withhold support. Only independent positive descriptions of
    # consistently incompatible framing can turn a shot-level visibility failure into a finding.
    windows = (composition or {}).get("windows", [])
    paired_frames = sum(
        len(
            {
                h.get("person_id")
                for h in row.get("hands", [])
                if h.get("person_id") is not None
            }
        )
        >= 2
        for row in rows
    )
    if (
        status == "unverified"
        and not paired_frames
        and len(windows) >= 3
        and all(
            w.get("working_hands") in {"one_visible", "none_visible"}
            and w["composition"]
            in {"isolated_body_part_or_object", "empty_setting", "one_person"}
            for w in windows
        )
    ):
        status = "contradicted"
        frames = [w["frames"][len(w["frames"]) // 2] for w in windows]
        desc = "The opening, middle and ending show at most one working hand; no native frame establishes working hands from two distinct participants. The required visible two-person transfer is missing."
        checks["shared_support"] = _check(status, desc, frames)
    coverage = {
        "total_frames": len(rows),
        "cup_observed": sum(bool(r.get("cup")) for r in rows),
        "paired_people_hands": paired_frames,
    }
    if identities:
        for role in ("giver_hand", "receiver_hand"):
            coverage[role + "_observed"] = sum(
                any(h["id"] == identities[role] for h in r["hands"]) for r in rows
            )
        fully_localized = {
            r["frame"]
            for r in rows
            if r.get("cup")
            and r["cup"]["id"] == identities["cup"]
            and {identities["giver_hand"], identities["receiver_hand"]}
            <= {h["id"] for h in r["hands"]}
        }
        coverage["both_working_hands_and_cup"] = len(fully_localized)
        events["release_bracket"] = [events["last_shared"], events["clear"]]
        events["unobserved_in_release_bracket"] = [
            n
            for n in range(events["last_shared"], events["clear"] + 1)
            if n not in fully_localized
        ]
    evidence = sorted({n for chk in checks.values() for n in chk["frames"]})
    findings = []
    if status == "contradicted":
        failed = next(c for c in checks.values() if c["status"] == "contradicted")
        frames = failed["frames"]
        findings.append(
            dict(
                category="action",
                severity="major",
                start_frame=min(frames),
                end_frame=max(frames),
                description=failed["description"],
                evidence_frames=frames,
                origin="tracked_handoff",
            )
        )
    return dict(
        revision=REVISION,
        status=status,
        details=desc,
        description=desc,
        direction=desc
        if status == "supported"
        else "Show the receiver's open approach, contact, giver release and solo carry in the same shot.",
        checks=checks,
        phases=events,
        coverage=coverage,
        identities=identities,
        evidence_frames=evidence,
        findings=findings,
    )
