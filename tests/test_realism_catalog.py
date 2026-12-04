"""The local production baseline uses the study population approved in the roadmap."""

from collections import Counter

from scripts.run_realism_baseline import _load_catalog


def test_local_baseline_population():
    families = {
        "Static geometry and support",
        "Identity and object permanence",
        "Rigidity and scale",
        "Kinematics",
        "Dynamics and stability",
        "Contact and collision",
        "Human articulation",
        "Cloth and deformation",
        "Fluids and granular materials",
        "Optics and lighting",
        "Causality and state transitions",
        "Time and cross-shot continuity",
    }
    scenarios = _load_catalog()
    assert {case["family"] for case in scenarios} == families
    assert Counter(case["split"] for case in scenarios) == {
        "development": 24,
        "holdout": 120,
    }
    assert len({case["id"] for case in scenarios}) == 144
    assert len({" ".join(case["prompt"].lower().split()) for case in scenarios}) == 144
    assert all(case["split"] == "development" for case in scenarios[:24])
