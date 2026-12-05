import json

import pytest

from studio.workers import realism_baseline as baseline


def test_configuration_pins_the_active_local_profile(monkeypatch):
    monkeypatch.setattr(baseline.shutil, "which", lambda name: name)
    monkeypatch.setattr(
        baseline.inference,
        "local_capabilities",
        lambda: {
            "video": {"configured": True, "model": "Wan Metal", "decoder": "fast"}
        },
    )
    monkeypatch.setattr(baseline.frame_review, "_vision_model", lambda: ("qwen", "abc"))
    monkeypatch.setenv("STUDIO_WAN_METAL_STEPS", "9")
    monkeypatch.setenv("STUDIO_WAN_METAL_WIDTH", "640")
    monkeypatch.setenv("STUDIO_WAN_METAL_CFG", "4.5")
    monkeypatch.setenv("OPENAI_API_KEY", "test-secret")
    config = baseline.configuration()
    generator = config["generator"]
    assert (generator["steps"], generator["width"], generator["cfg_scale"]) == (
        9,
        640,
        4.5,
    )
    assert generator["weight_sha256"] == [
        record[4] for record in baseline.mac_motion.weight_manifest("fast")
    ]
    assert config["reviewer"]["model_digest"] == "abc"
    assert "test-secret" not in json.dumps(config)


def test_generate_one_take_without_exposing_the_review_cue(tmp_path, monkeypatch):
    def generate(kind, prompt, path, **settings):
        assert (kind, prompt, path) == ("video", "A ball rolls.", tmp_path / "take.mp4")
        assert settings == {"aspect": "16:9", "duration": 5, "seed": 11}
        return {"sha256": "content digest"}

    monkeypatch.setattr(baseline.inference, "generate_local", generate)
    result = baseline.generate({"prompt": "A ball rolls."}, tmp_path / "take.mp4", 11)
    assert result["sha256"] == "content digest"


@pytest.mark.parametrize(
    "family,prompt,handoff",
    [
        ("Human articulation", "A customer takes the weight of the cup.", True),
        (
            "Human articulation",
            "The runner grips it while a teammate still holds it, then carries it alone.",
            True,
        ),
        (
            "Human articulation",
            "The runner grips the baton while jogging. The spectator holds a sign.",
            False,
        ),
        ("Human articulation", "A runner bends one knee.", False),
        ("Kinematics", "A day passes on a clock face.", False),
    ],
)
def test_review_preserves_evidence_and_leaves_editor_decision_open(
    tmp_path, monkeypatch, family, prompt, handoff
):
    path = tmp_path / "take.mp4"
    case = {"family": family, "prompt": prompt, "cue": "Follow the transition."}

    def review(path_arg, *, mode, instruction, review_handoff):
        assert path_arg == path and mode == "visual" and review_handoff is handoff
        assert prompt in instruction and case["cue"] in instruction
        result = {"findings": [], "unassessed_frames": 2}
        if handoff:
            result["handoff_evidence"] = {
                "revision": baseline.frame_review.HANDOFF_REVISION
            }
        return result

    monkeypatch.setattr(baseline.frame_review, "review_frames", review)
    result = baseline.review(case, path)
    assert result["editor_acceptance"] is None
    assert result["unassessed_frames"] == 2


def test_validate_returned_provider_evidence():
    config = {
        "generator": {"weight_sha256": ["frozen"], "steps": 12},
        "reviewer": {"model_digest": "frozen", "revision": "v4"},
    }
    baseline.validate_generation(config, {"weight_sha256": ["frozen"], "steps": 12})
    with pytest.raises(ValueError, match="weight_sha256"):
        baseline.validate_generation(config, {"weight_sha256": ["new"], "steps": 12})
    visual = {
        "model_digest": "frozen",
        "revision": "v4",
        "mode": "visual",
        "visual_reviewed": True,
    }
    baseline.validate_review(config, visual)
    with pytest.raises(ValueError, match="model_digest"):
        baseline.validate_review(config, {**visual, "model_digest": "new"})
    with pytest.raises(ValueError, match="visual review"):
        baseline.validate_review(config, {**visual, "visual_reviewed": False})
