from studio.workers import tracked_review


def outcome(status, findings):
    return {
        "revision": "transfer-test",
        "status": status,
        "direction": "Show the full transfer.",
        "findings": findings,
        "tracks": {"configuration": {"model": "test"}, "frame_count": 8},
    }


def test_merge_counts_witnesses_and_keeps_independent_whole_shot_review():
    prior = dict(
        frame_count=8,
        review_signature="previous",
        findings=[],
        review_hints=[],
        action_evidence={"status": "unverified"},
    )
    finding = dict(
        category="action",
        severity="major",
        start_frame=1,
        end_frame=6,
        evidence_frames=[1, 6],
        description="The expected transfer is absent.",
    )
    revised = tracked_review.merge_tracked_handoff(
        prior, outcome("contradicted", [finding])
    )
    assert revised["affected_frames"] == 2
    assert revised["mistake_ratio"] == 0.25
    assert revised["action_evidence"] is prior["action_evidence"]
    assert [f["start_frame"] for f in revised["findings"]] == [1, 6]
    assert len(prior["findings"]) == 0
    assert revised["handoff_evidence"]["status"] == "contradicted"
    second = tracked_review.merge_tracked_handoff(prior, outcome("supported", []))
    assert second["review_signature"] == revised["review_signature"]


def test_cup_scope_and_worker_configuration(monkeypatch):
    assert tracked_review.is_cup_brief("She hands a coffee mug to him.")
    assert not tracked_review.is_cup_brief("Two occupied hands pass a baton.")
    monkeypatch.setenv("STUDIO_TRACK_CUP_HANDOFF", "0")
    assert not tracked_review.tracking_enabled()
    monkeypatch.setenv("STUDIO_TRACK_CUP_HANDOFF", "1")
    assert tracked_review.tracking_enabled()
