"""Run inside the selected model's separate Python environment."""

import json
import sys
from importlib.metadata import version
from pathlib import Path


def run(job):
    if job.get("engine") == "mlx":
        from mflux.models.flux2.variants.edit.flux2_klein_edit import Flux2KleinEdit
        from mflux.models.flux2.variants.txt2img.flux2_klein import Flux2Klein

        width, height = (1024, 576) if job["aspect"] == "16:9" else (576, 1024)
        model_cls = Flux2KleinEdit if job["reference"] else Flux2Klein
        model = model_cls(model_path=job["model_dir"])
        conditioning = {"image_paths": [job["reference"]]} if job["reference"] else {}
        result = model.generate_image(
            seed=job["seed"],
            prompt=job["prompt"],
            width=width,
            height=height,
            num_inference_steps=4,
            guidance=1.0,
            **conditioning,
        )
        result.image.save(job["output"], format="PNG")
        return {
            "backend": "metal",
            "mflux": version("mflux"),
            "mlx": version("mlx"),
            "steps": 4,
            "guidance": 1.0,
        }
    import torch

    available = {
        "cpu": True,
        "mps": torch.backends.mps.is_available(),
        "cuda": torch.cuda.is_available(),
    }
    device = job.get("device", "auto")
    if device == "auto":
        device = next(name for name in ("cuda", "mps", "cpu") if available[name])
    if not available.get(device):
        raise ValueError(f"The configured torch device {device!r} is unavailable.")
    torch.manual_seed(job["seed"])
    if job["kind"] == "image":
        from diffusers import Flux2KleinPipeline
        from PIL import Image

        supports_bf16 = (device == "cuda" and torch.cuda.is_bf16_supported()) or (
            device == "mps" and torch.backends.mps.is_macos_or_newer(14, 0)
        )
        dtype = torch.bfloat16 if supports_bf16 else torch.float16
        pipe = Flux2KleinPipeline.from_pretrained(
            job["model_dir"],
            local_files_only=True,
            torch_dtype=torch.float32 if device == "cpu" else dtype,
        )
        if device == "cuda":
            pipe.enable_model_cpu_offload()
        else:
            pipe.to(device)
        width, height = (1024, 576) if job["aspect"] == "16:9" else (576, 1024)
        ref = Image.open(job["reference"]).convert("RGB") if job["reference"] else None
        image = pipe(
            prompt=job["prompt"],
            width=width,
            height=height,
            image=ref,
            generator=torch.Generator("cpu").manual_seed(job["seed"]),
            guidance_scale=1.0,
            num_inference_steps=4,
        ).images[0]
        image.save(job["output"], "PNG")
        return {
            "backend": device,
            "torch": torch.__version__,
            "diffusers": version("diffusers"),
            "steps": 4,
            "guidance": 1.0,
        }
    else:
        import soundfile as sf
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS

        model = ChatterboxMultilingualTTS.from_local(job["model_dir"], device=device)
        wav = model.generate(
            job["prompt"],
            language_id=job["language"],
            audio_prompt_path=job["reference"],
        )
        sf.write(job["output"], wav.detach().cpu().squeeze(0).numpy(), model.sr)
        return {
            "backend": device,
            "torch": torch.__version__,
            "chatterbox_tts": version("chatterbox-tts"),
        }


if __name__ == "__main__":
    job = json.load(sys.stdin)
    runtime = run(job)
    if job.get("runtime_info"):
        Path(job["runtime_info"]).write_text(json.dumps(runtime), encoding="utf-8")
