"""Local source inspection. No media or transcript is sent to a hosted service."""

import base64
import os
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageOps, UnidentifiedImageError

from . import connectors
from .connectors import ROUTES, ProviderError


def _decode(path: Path, output: list[str], stdout, *, timeout: int = 45) -> None:
    cmd = shutil.which("ffmpeg")
    if not cmd:
        raise ProviderError("Install FFmpeg to inspect audio or video references.")
    try:
        subprocess.run(
            [
                cmd,
                "-nostdin",
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-format_whitelist",
                "mov,matroska,webm,avi,mpegts,mp3,wav,flac,ogg,aac,aiff",
                "-i",
                str(path.resolve()),
                *output,
            ],
            check=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        raise ProviderError(
            "FFmpeg could not read that audio or video reference."
        ) from None


def _frame(path: Path, video: bool) -> bytes:
    try:
        if video:
            with TemporaryDirectory() as directory:
                frame = Path(directory) / "frame.jpg"
                _decode(
                    path,
                    [
                        "-map",
                        "0:v:0",
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale='min(960,iw)':'min(960,ih)':force_original_aspect_ratio=decrease",
                        "-y",
                        str(frame),
                    ],
                    subprocess.DEVNULL,
                )
                return frame.read_bytes()
        with Image.open(path) as image:
            if image.width * image.height > 50_000_000:
                raise ProviderError(
                    "Choose a reference image smaller than 50 megapixels."
                )
            image.thumbnail((960, 960))
            output = BytesIO()
            ImageOps.exif_transpose(image).convert("RGB").save(
                output, "JPEG", quality=84
            )
            return output.getvalue()
    except (OSError, Image.DecompressionBombError, UnidentifiedImageError):
        raise ProviderError(
            "Could not decode the reference image or video frame."
        ) from None


def _transcribe(path: Path) -> dict:
    config = os.getenv("STUDIO_WHISPER_MODEL", "")
    weights = Path(config).expanduser()
    executable = shutil.which("whisper")
    if not config or not weights.is_file() or not executable:
        raise ProviderError(
            "Audio inspection requires the whisper executable and STUDIO_WHISPER_MODEL pointing to installed .pt weights."
        )
    with TemporaryDirectory() as directory:
        wav = Path(directory) / "source.wav"
        _decode(
            path,
            ["-map", "0:a:0", "-t", "60", "-ac", "1", "-ar", "16000", "-y", str(wav)],
            subprocess.DEVNULL,
        )
        try:
            subprocess.run(
                [
                    executable,
                    str(wav),
                    "--model",
                    str(weights.resolve()),
                    "--device",
                    "cpu",
                    "--fp16",
                    "False",
                    "--output_format",
                    "txt",
                    "--output_dir",
                    directory,
                    "--verbose",
                    "False",
                    "--threads",
                    "2",
                ],
                timeout=180,
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            transcript = (
                (Path(directory) / "source.txt").read_text(encoding="utf-8").strip()
            )
        except (OSError, subprocess.SubprocessError, UnicodeError):
            raise ProviderError(
                "Local Whisper could not transcribe this reference."
            ) from None
    return {
        "provider": "whisper",
        "model": weights.name,
        "method": "speech_transcription",
        "scope": "Spoken words in the first 60 seconds; review the transcription.",
        "text": transcript or "No speech recognized.",
        "usage": {"estimated_cost_usd": 0.0},
    }


def inspect_asset(path: Path, media_type: str, instruction: str = "") -> dict:
    """Describe one image/frame or transcribe up to one minute of audio."""
    from . import _allow

    if not path.is_file():
        raise ProviderError("The reference file is unavailable.")
    if not isinstance(instruction, str) or len(instruction) > 4000:
        raise ProviderError("Keep inspection directions within 4,000 characters.")
    kind = media_type.partition("/")[0]
    if kind == "audio":
        return _transcribe(path)
    if kind not in ("image", "video"):
        raise ProviderError("Local visual inspection accepts image or video files.")
    route = ROUTES["ollama"]
    _allow(route)
    model = os.getenv("STUDIO_OLLAMA_VISION_MODEL", "qwen3-vl:8b-instruct")
    if not model or len(model) > 128 or model.casefold().endswith("cloud"):
        raise ProviderError("Select an installed local Ollama vision model.")
    capabilities = connectors.check_model(route, model, "")
    if "vision" not in capabilities:
        raise ProviderError(
            "The configured Ollama model does not advertise vision support."
        )
    image = base64.b64encode(_frame(path, kind == "video")).decode("ascii")
    prompt = "Describe visible elements relevant to production: character, action, setting, light, color and framing."
    if instruction.strip():
        prompt += "\nUser direction: " + instruction
    result = connectors._request(
        route,
        "",
        "/api/chat",
        {
            "model": model,
            "stream": False,
            "messages": [{"role": "user", "content": prompt, "images": [image]}],
            "options": {"num_predict": 512},
        },
    )
    message = result.get("message") or {}
    text = message.get("content") if isinstance(message, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ProviderError("The vision model returned no description.")
    return {
        "provider": "ollama",
        "model": model,
        "method": "visual_description",
        "text": text.strip(),
        "scope": "First decoded video frame only."
        if kind == "video"
        else "One source image.",
        "usage": {
            "input_tokens": result.get("prompt_eval_count"),
            "output_tokens": result.get("eval_count"),
            "estimated_cost_usd": 0.0,
        },
    }
