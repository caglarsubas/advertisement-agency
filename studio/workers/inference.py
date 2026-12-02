"""Local-only media generation. Model files and Python runtimes are operator-provisioned."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MODELS = {
    "image": ("FLUX.2-klein-4B", "FLUX", "model_index.json"),
    "video": ("Wan2.2-TI2V-5B", "WAN", "config.json"),
    "voice": ("Chatterbox Multilingual", "CHATTERBOX", "ve.pt"),
}


def local_capabilities() -> dict:
    result = {}
    for kind, (model, prefix, marker) in MODELS.items():
        engine = (
            "mlx"
            if kind == "image" and os.getenv("STUDIO_FLUX_ENGINE") == "mlx"
            else "upstream"
        )
        if engine == "mlx":
            marker = "transformer/model.safetensors.index.json"
            model += " (MLX)"
        folder = os.getenv(f"STUDIO_{prefix}_MODEL_DIR")
        python = os.path.expanduser(
            os.getenv(f"STUDIO_{prefix}_PYTHON", sys.executable)
        )
        configured = bool(
            folder
            and (Path(folder).expanduser() / marker).is_file()
            and shutil.which(python)
        )
        if kind == "video":
            repo = os.getenv("STUDIO_WAN_REPO")
            configured = bool(
                configured
                and repo
                and (Path(repo).expanduser() / "generate.py").is_file()
            )
        result[kind] = {
            "model": model,
            "engine": engine,
            "configured": configured,
            "reason": "Local files configured. First generation verifies the runtime."
            if configured
            else f"Configure STUDIO_{prefix}_MODEL_DIR, its runtime"
            + (" and STUDIO_WAN_REPO." if kind == "video" else "."),
        }
    if os.getenv("STUDIO_WAN_METAL_DIR"):
        from . import mac_motion

        result["video"] = mac_motion.capability()
    return result


def generate_local(
    kind: str,
    prompt: str,
    output_path: Path,
    *,
    reference: Path | None = None,
    end_reference: Path | None = None,
    language: str = "en",
    aspect: str = "16:9",
    duration: float = 5,
    seed: int = 42,
) -> dict:
    if (
        kind not in MODELS
        or aspect not in ("16:9", "9:16")
        or language not in ("en", "tr")
    ):
        raise ValueError("Unsupported generation kind, language or aspect")
    if not prompt.strip() or not 0 < len(prompt) <= 16000:
        raise ValueError("Enter a prompt between 1 and 16,000 characters")
    if (
        kind == "video" and (not math.isfinite(duration) or not 0 < duration <= 15)
    ) or not 0 <= seed < 2**31:
        raise ValueError(
            "Use a shot length up to 15 seconds and a nonnegative 31-bit seed"
        )
    output_path = Path(output_path).resolve()
    expected = {"image": ".png", "video": ".mp4", "voice": ".wav"}[kind]
    if output_path.suffix.lower() != expected:
        raise ValueError(f"{kind} output must end in {expected}")
    if end_reference is not None:
        if kind != "video" or not reference:
            raise ValueError(
                "An end frame requires a video take with a starting image."
            )
        if not os.getenv("STUDIO_WAN_METAL_DIR"):
            raise ValueError(
                "End-frame conditioning requires the local Metal Wan worker."
            )
        end_reference = Path(end_reference).resolve(strict=True)
    if reference is not None:
        reference = Path(reference).resolve(strict=True)
    status = local_capabilities()[kind]
    if not status["configured"]:
        raise RuntimeError(status["reason"])
    if kind == "video" and os.getenv("STUDIO_WAN_METAL_DIR"):
        from . import mac_motion

        return mac_motion.generate(
            prompt,
            output_path,
            reference=reference,
            end_reference=end_reference,
            aspect=aspect,
            duration=duration,
            seed=seed,
        )
    model, prefix, _ = MODELS[kind]
    directory = str(
        Path(os.environ[f"STUDIO_{prefix}_MODEL_DIR"]).expanduser().resolve()
    )
    python = os.path.expanduser(
        os.environ.get(f"STUDIO_{prefix}_PYTHON", sys.executable)
    )
    # Model code receives the local runtime and GPU configuration without provider credentials.
    runtime_keys = {
        "PATH",
        "HOME",
        "LANG",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
        "WINDIR",
        "HF_HOME",
        "XDG_CACHE_HOME",
        "DYLD_LIBRARY_PATH",
        "LD_LIBRARY_PATH",
        "OMP_NUM_THREADS",
        "USERPROFILE",
    }
    env = {
        k: v
        for k, v in os.environ.items()
        if k in runtime_keys
        or k.startswith(("LC_", "CUDA_", "CUBLAS_", "PYTORCH_", "MLX_", "MPS_"))
    }
    env.update(
        HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_path.parent) as tmp:
        generated = Path(tmp) / ("take" + expected)
        cwd = None
        if kind == "video":
            cwd = str(Path(os.environ["STUDIO_WAN_REPO"]).expanduser().resolve())
            frame_count = max(5, 4 * round((duration * 24 - 1) / 4) + 1)
            cmd = [
                python,
                str(Path(cwd) / "generate.py"),
                "--task",
                "ti2v-5B",
                "--ckpt_dir",
                directory,
                "--size",
                "1280*704" if aspect == "16:9" else "704*1280",
                "--offload_model",
                "True",
                "--convert_model_dtype",
                "--t5_cpu",
                "--frame_num",
                str(frame_count),
                "--base_seed",
                str(seed),
                "--save_file",
                str(generated),
                "--prompt",
                prompt,
            ]
            if reference:
                cmd.extend(["--image", str(reference)])
            stdin = None
        else:
            cmd = [python, str(Path(__file__).with_name("model_runtime.py"))]
            stdin = json.dumps(
                {
                    "kind": kind,
                    "device": os.getenv(f"STUDIO_{prefix}_DEVICE", "auto"),
                    "engine": status["engine"],
                    "model_dir": directory,
                    "prompt": prompt,
                    "language": language,
                    "reference": str(reference) if reference else None,
                    "aspect": aspect,
                    "seed": seed,
                    "output": str(generated),
                    "runtime_info": str(Path(tmp) / "runtime.json"),
                }
            )
        run = subprocess.run(
            cmd,
            input=stdin,
            text=True,
            capture_output=True,
            cwd=cwd,
            env=env,
            timeout=7200,
        )
        if run.returncode or not generated.is_file() or not generated.stat().st_size:
            raise RuntimeError(
                f"{model} did not produce a {kind} take. " + run.stderr[-1500:]
            )
        if kind == "image":
            from PIL import Image

            with Image.open(generated) as frame:
                if frame.format != "PNG":
                    raise ValueError(
                        "The image worker returned an unexpected file format"
                    )
                details = {"width": frame.width, "height": frame.height}
                frame.verify()
        else:
            from .media_io import _probe

            probe = _probe(generated)
            expected_stream = "audio" if kind == "voice" else "video"
            if (
                not any(s["codec_type"] == expected_stream for s in probe["streams"])
                or float(probe["format"].get("duration", 0)) <= 0
            ):
                raise ValueError(f"The {kind} worker returned an empty or invalid take")
            details = {"probe": probe}
        runtime_info = Path(tmp) / "runtime.json"
        if runtime_info.is_file():
            details["runtime"] = json.loads(runtime_info.read_text())
        if reference:
            with reference.open("rb") as source:
                details["reference_sha256"] = hashlib.file_digest(
                    source, "sha256"
                ).hexdigest()
        with generated.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        generated.replace(output_path)
    return {
        "kind": kind,
        "model": status["model"],
        "engine": status["engine"],
        "revision": os.getenv(f"STUDIO_{prefix}_REVISION", "operator-provisioned"),
        "seed": seed,
        "sha256": digest,
        "provider": "local",
        "file": output_path.name,
        **details,
    }
