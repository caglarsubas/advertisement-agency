"""Run one frozen studio baseline case with the local motion and visual workers."""

import hashlib
import math
import os
import shutil
from fractions import Fraction
from pathlib import Path

from ..ingredients import describes_handoff
from . import frame_review, inference, mac_motion, tracked_review


DURATION_SECONDS = 5
ASPECT = "16:9"


def _upstream_revisions():
    repo = Path(os.environ["STUDIO_WAN_REPO"]).expanduser()
    model_dir = Path(os.environ["STUDIO_WAN_MODEL_DIR"]).expanduser()
    return {
        "runtime_sha256": hashlib.sha256(
            (repo / "generate.py").read_bytes()
        ).hexdigest(),
        "config_sha256": hashlib.sha256(
            (model_dir / "config.json").read_bytes()
        ).hexdigest(),
    }


def configuration() -> dict:
    """Identify the active workers without loading weights or synthesizing media."""
    video = inference.local_capabilities()["video"]
    if not video["configured"]:
        raise RuntimeError(video["reason"])
    for executable in ("ffmpeg", "ffprobe"):
        if not shutil.which(executable):
            raise RuntimeError(f"Install {executable} for the local realism baseline.")
    generator = {"model": video["model"], "mode": "text_to_video", "provider": "local"}
    if "decoder" in video:
        steps, width = mac_motion._quality()
        cfg = float(os.getenv("STUDIO_WAN_METAL_CFG", "5"))
        if not math.isfinite(cfg) or not 1 <= cfg <= 15:
            raise ValueError("Wan classifier-free guidance must be between 1 and 15.")
        manifest = mac_motion.weight_manifest(video["decoder"])
        generator.update(
            revision=mac_motion.SOURCE_REVISION,
            runtime_revision=mac_motion.RUNTIME_REVISION,
            decoder=video["decoder"],
            weight_sha256=[record[4] for record in manifest],
            width=width,
            steps=steps,
            cfg_scale=cfg,
            fps=16,
        )
    else:
        # The upstream runner uses an operator-provisioned checkpoint and script.
        generator.update(
            revision=os.getenv("STUDIO_WAN_REVISION", "operator-provisioned"),
            **_upstream_revisions(),
            width=1280,
            fps=24,
        )
    # This checks the loopback Ollama server for installed vision weights and
    # rejects aliases that would delegate inference to a cloud model.
    model, digest = frame_review._vision_model()
    return {
        "version": 1,
        "duration_seconds": DURATION_SECONDS,
        "aspect": ASPECT,
        "generator": generator,
        "reviewer": {
            "provider": "ollama",
            "model": model,
            "model_digest": digest,
            "revision": frame_review.REVIEW_REVISION,
            "handoff_revision": frame_review.HANDOFF_REVISION,
            "window_frames": frame_review.WINDOW,
            **_cup_tracking_profile(),
        },
    }


def _cup_tracking_profile(evidence=None):
    if not tracked_review.tracking_enabled():
        return {}
    if evidence and "tracks" in evidence:
        return {
            "cup_tracking_profile": [
                evidence["revision"],
                evidence["tracks"]["configuration"],
            ]
        }
    from .handoff_events import REVISION
    from .handoff_tracking import tracking_configuration

    profile = tracking_configuration()
    if not profile["available"]:
        raise ValueError("The enabled cup tracking worker is unavailable.")
    return {"cup_tracking_profile": [REVISION, profile]}


def generate(case: dict, destination: Path, seed: int) -> dict:
    """Generate a single baseline take from the locked prompt and seed."""
    result = inference.generate_local(
        "video",
        case["prompt"],
        destination,
        duration=DURATION_SECONDS,
        aspect=ASPECT,
        seed=seed,
    )
    if result.get("engine") == "upstream":
        stream = next(
            s for s in result["probe"]["streams"] if s["codec_type"] == "video"
        )
        result.update(
            **_upstream_revisions(),
            mode="text_to_video",
            width=stream["width"],
            fps=float(Fraction(stream["avg_frame_rate"])),
        )
    return result


def validate_generation(config: dict, metadata: dict) -> None:
    for key, expected in config["generator"].items():
        if metadata.get(key) != expected:
            raise ValueError(f"Generated take differs from the frozen {key}.")


def validate_review(config: dict, result: dict) -> None:
    if result.get("mode") != "visual" or not result.get("visual_reviewed"):
        raise ValueError("Baseline requires a completed visual review.")
    for key, expected in config["reviewer"].items():
        if result.get(key) != expected:
            raise ValueError(f"Visual review differs from the frozen {key}.")


def review(case: dict, path: Path) -> dict:
    """Return the production review, its exact direction and an open editor verdict."""
    instruction = (
        f"Shot brief: {case['prompt']}\n"
        f"Physical family: {case['family']}. Expected visible evidence: {case['cue']}\n"
        "Report what the delivered frames actually show. If the evidence is hidden, "
        "out of frame or ambiguous, identify the uncertain frames."
    )
    handoff = case["family"] == "Human articulation" and describes_handoff(
        {"title": "", "description": case["prompt"]}, case["cue"]
    )
    assessment = frame_review.review_frames(
        path, mode="visual", instruction=instruction, review_handoff=handoff
    )
    return {
        **assessment,
        "provider": "ollama",
        "window_frames": frame_review.WINDOW,
        "handoff_revision": frame_review.HANDOFF_REVISION,
        **_cup_tracking_profile(assessment.get("handoff_evidence")),
        "review_instruction": instruction,
        "editor_acceptance": None,
    }
