import json

import pytest
from PIL import Image

from studio.workers import family_review


@pytest.fixture
def frames(tmp_path):
    paths = []
    for n in range(9):
        path = tmp_path / f"{n}.png"
        Image.new("RGB", (32, 20), (20 + n, 80, 90)).save(path)
        paths.append(path)
    return paths


def model_response(monkeypatch, decision, *, middle=4):
    calls = []
    inventory = {
        "beginning": "One green shape rests on the counter.",
        "middle": "The same shape is beside the stripe.",
        "ending": "The shape is still beside the same stripe.",
        "change_relative_to_scene": "The shape stays still relative to the counter.",
    }
    comparison = {
        "beginning": {"frame": 0, "visible": inventory["beginning"]},
        "middle": {"frame": middle, "visible": inventory["middle"]},
        "ending": {"frame": 8, "visible": inventory["ending"]},
        "difference_or_agreement": "The shape never crosses the stripe.",
    }
    responses = iter((json.dumps(inventory), json.dumps(comparison), decision))

    def request(route, key, endpoint, payload):
        calls.append(payload)
        return {"message": {"content": next(responses)}}

    monkeypatch.setattr(family_review.connectors, "_request", request)
    return calls


@pytest.mark.parametrize(
    "code,status", [("M", "missing"), ("S", "supported"), ("U", "unverified")]
)
def test_family_evidence_sources_and_decisions(frames, monkeypatch, code, status):
    calls = model_response(monkeypatch, code)
    brief = "A carton crosses a stripe."
    evidence = family_review.assess_family(frames, brief, "local")
    assert evidence["status"] == status
    assert brief not in calls[0]["messages"][0]["content"]
    assert len(calls[0]["messages"][0]["images"]) == 3
    assert brief in calls[1]["messages"][0]["content"]
    assert "images" not in calls[2]["messages"][0]
    assert evidence["overview_frames"] == list(range(9))
    assessment = {"frame_count": 9, "findings": [{"start_frame": 4, "end_frame": 5}]}
    result = family_review.merge_family(assessment, evidence)
    assert [f["start_frame"] for f in result["findings"][1:]] == (
        [0, 4, 8] if code == "M" else []
    )
    assert result["affected_frames"] == (4 if code == "M" else 2)
    assert assessment["findings"] == [{"start_frame": 4, "end_frame": 5}]


def test_phase_citation_and_incomplete_timeline_do_not_become_findings(
    frames, monkeypatch
):
    model_response(monkeypatch, "M", middle=8)
    invalid = family_review.assess_family(frames, "A carton crosses.", "local")
    assert invalid["status"] == "unverified" and invalid["error"]
    assert invalid["findings"] == []
    model_response(monkeypatch, "M")
    monkeypatch.setattr(family_review, "MAX_OVERVIEW_FRAMES", 6)
    sampled = family_review.assess_family(frames, "A carton crosses.", "local")
    assert sampled["status"] == "unverified" and sampled["reason"]
    assert sampled["findings"] == []
