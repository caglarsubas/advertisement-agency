"""Pinned Wan2.2 TI2V-5B model assets for stable-diffusion.cpp on Apple Silicon."""

import hashlib
import math
import os
import platform
import shutil
import subprocess
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageOps

RUNTIME_REVISION = "77b72a2efed78f55de26892c7e909cee001e8b83"
SOURCE_REVISION = "921dbaf3f1674a56f47e83fb80a34bac8a8f203e"
# (repository, immutable revision, file, byte length, sha256)
FILES = (
    (
        "QuantStack/Wan2.2-TI2V-5B-GGUF",
        "57437632ddd08bdcbd1508c866aa22e126ed51d2",
        "Wan2.2-TI2V-5B-Q4_K_S.gguf",
        3116380512,
        "ab4195ecd022e57455672771d8ec14c2589efc9ddd6b96c3578fbb326797bdbb",
    ),
    (
        "city96/umt5-xxl-encoder-gguf",
        "b535255bee98c2b0a59ea7c0ae2dcd0c6657b3b7",
        "umt5-xxl-encoder-Q4_K_M.gguf",
        3655145312,
        "17cf97a5bbbc60a646d6105b832b6f657ce904a8a1ad970e4b59df0c67584a40",
    ),
    (
        "Comfy-Org/Wan-2.2",
        "5df3a4a3ed0628002308022198249dbbbd045d09",
        "split_files/vae/wan2.2_vae.safetensors",
        1409400960,
        "e40321bd36b9709991dae2530eb4ac303dd168276980d3e9bc4b6e2b75fed156",
    ),
)


TINY_VAE = (
    "madebyollin/taehv",
    "9055eee0391548d1787938d040a161cbe396bf98",
    "safetensors/taew2_2.safetensors",
    22848048,
    "b84609b2a133d48434bd9636bfcb44bf05168dc436e2d3cecf26256faa1f5325",
)


def weight_manifest(mode):
    if mode == "fast":
        return (*FILES[:2], TINY_VAE)
    if mode == "full":
        return FILES
    raise ValueError("Select fast or full for STUDIO_WAN_METAL_DECODER.")


def _decoder():
    return os.getenv("STUDIO_WAN_METAL_DECODER", "fast")


def _files(directory: Path) -> list[Path]:
    return [
        directory / Path(file).name for _, _, file, _, _ in weight_manifest(_decoder())
    ]


def capability() -> dict:
    directory = Path(os.getenv("STUDIO_WAN_METAL_DIR", "")).expanduser()
    cli = os.getenv("STUDIO_SD_CLI")
    reason = None
    if _decoder() not in ("fast", "full"):
        reason = "Select fast or full for STUDIO_WAN_METAL_DECODER."
    elif platform.system() != "Darwin" or platform.machine() != "arm64":
        reason = "The Metal worker requires Apple Silicon."
    elif not cli or not shutil.which(cli):
        reason = "Set STUDIO_SD_CLI to the compiled Metal-enabled sd-cli."
    elif not os.getenv("STUDIO_WAN_METAL_DIR") or any(
        not p.is_file() or p.stat().st_size != manifest[3]
        for p, manifest in zip(_files(directory), weight_manifest(_decoder()))
    ):
        reason = (
            "Provision the three pinned Wan model files and set STUDIO_WAN_METAL_DIR."
        )
    elif not shutil.which("ffmpeg"):
        reason = "Install FFmpeg to encode the generated frames."
    return {
        "model": "Wan2.2-TI2V-5B · Metal Q4",
        "configured": reason is None,
        "decoder": _decoder(),
        "capabilities": [
            "text_to_video",
            "image_to_video",
            "first_last_frame_to_video",
        ],
        "reason": reason
        or "Local model files present. Generation verifies their checksums.",
    }


@lru_cache(maxsize=8)
def _verified(path: Path, inode: int, mtime: int, size: int, digest: str) -> bool:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


def _quality() -> tuple[int, int]:
    try:
        steps = int(os.getenv("STUDIO_WAN_METAL_STEPS", "12"))
        width = int(os.getenv("STUDIO_WAN_METAL_WIDTH", "512"))
    except ValueError:
        raise ValueError(
            "The Metal step count and landscape width must be integers."
        ) from None
    if not 1 <= steps <= 50 or width not in (512, 640, 768, 832, 1024, 1280):
        raise ValueError(
            "Use 1–50 sampling steps and a supported Metal width (512, 640, 768, 832, 1024 or 1280)."
        )
    return steps, width


def _check_runtime(cli: str) -> None:
    try:
        version = subprocess.run(
            [cli, "--version"], capture_output=True, timeout=10, text=True, check=True
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Unable to check the native Metal runtime version.") from None
    if RUNTIME_REVISION[:7] not in version.stdout + version.stderr:
        raise ValueError(
            "Build the pinned stable-diffusion.cpp revision for this worker."
        )


@contextmanager
def _metal_slot(timeout_seconds=7200):
    """Serialize work on one device; a surviving native child retains the lock."""
    import fcntl

    default = (
        Path.home() / ".cache" / "advertisement-agency" / "locks" / "wan-metal.lock"
    )
    path = Path(os.getenv("STUDIO_WAN_METAL_LOCK_FILE", str(default)))
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_seconds
    with path.open("a+b") as slot:
        while True:
            try:
                fcntl.flock(slot.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "Timed out waiting for the local Metal device."
                    ) from None
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
        yield slot


def generate(
    prompt: str,
    output_path: Path,
    *,
    reference: Path | None = None,
    end_reference: Path | None = None,
    aspect: str = "16:9",
    duration: float = 2,
    seed: int = 42,
) -> dict:
    """Run the pinned local CLI with optional start and end image conditioning."""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 16000:
        raise ValueError("Enter a non-empty motion prompt of up to 16,000 characters.")
    if (
        aspect not in ("16:9", "9:16")
        or not math.isfinite(duration)
        or not 0 < duration <= 15
    ):
        raise ValueError("Choose a supported aspect and a shot of at most 15 seconds.")
    if not 0 <= seed < 2**31 or output_path.suffix.lower() != ".mp4":
        raise ValueError("Use a valid seed and an MP4 destination.")
    fps = 16
    output_frames = round(duration * fps)
    if end_reference is not None and (reference is None or output_frames < 2):
        raise ValueError(
            "End-frame guidance needs a starting image and at least two output frames."
        )
    status = capability()
    if not status["configured"]:
        raise ValueError(status["reason"])
    directory = Path(os.environ["STUDIO_WAN_METAL_DIR"]).expanduser().resolve()
    cli = shutil.which(os.environ["STUDIO_SD_CLI"])
    _check_runtime(cli)
    paths = _files(directory)
    manifest = weight_manifest(_decoder())
    for p, record in zip(paths, manifest):
        stat = p.stat()
        if not _verified(p, stat.st_ino, stat.st_mtime_ns, stat.st_size, record[4]):
            raise ValueError(f"Local weights failed SHA-256 verification for {p.name}.")
    steps, long_edge = _quality()
    guidance = float(os.getenv("STUDIO_WAN_METAL_CFG", "5"))
    if not math.isfinite(guidance) or not 1 <= guidance <= 15:
        raise ValueError("Wan classifier-free guidance must be between 1 and 15.")
    short_edge = 32 * round(long_edge * 9 / 16 / 32)
    width, height = (
        (long_edge, short_edge) if aspect == "16:9" else (short_edge, long_edge)
    )
    exact_short = long_edge * 9 // 16
    output_width, output_height = (
        (long_edge, exact_short) if aspect == "16:9" else (exact_short, long_edge)
    )
    frames = max(5, 4 * math.ceil((duration * fps - 1) / 4) + 1)
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_path.parent) as work:
        scratch = Path(work)
        avi = scratch / "take.avi"
        cmd = [
            cli,
            "-M",
            "vid_gen",
            "--diffusion-model",
            str(paths[0]),
            "--t5xxl",
            str(paths[1]),
            "--taesd" if _decoder() == "fast" else "--vae",
            str(paths[2]),
            "-p",
            prompt,
            "-W",
            str(width),
            "-H",
            str(height),
            "--video-frames",
            str(frames),
            "--fps",
            str(fps),
            "--steps",
            str(steps),
            "--cfg-scale",
            str(guidance),
            "--sampling-method",
            "euler",
            "--flow-shift",
            "3",
            "--seed",
            str(seed),
            "--offload-to-cpu",
            "--mmap",
            "--backend",
            "diffusion=metal,vae=metal,te=cpu",
            "--flash-attn",
            "on",
            "-o",
            str(avi),
        ]
        if _decoder() == "full":
            cmd.extend(
                [
                    "--temporal-tiling",
                    "--extra-tiling-args",
                    "temporal_tile_frames=4,temporal_decode_frames=2",
                ]
            )
        reference_hashes = {}
        for anchor, label, flag, key in (
            (reference, "start", "-i", "reference_sha256"),
            (end_reference, "end", "--end-img", "end_reference_sha256"),
        ):
            if anchor is None:
                continue
            with anchor.open("rb") as stream:
                reference_hashes[key] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
            with Image.open(anchor) as img:
                if img.width * img.height > 50_000_000:
                    raise ValueError(
                        "Use a conditioning image smaller than 50 megapixels."
                    )
                frame = ImageOps.fit(
                    ImageOps.exif_transpose(img).convert("RGB"),
                    (width, height),
                    method=Image.Resampling.LANCZOS,
                )
                frame.save(scratch / f"{label}.png")
            cmd.extend([flag, str(scratch / f"{label}.png")])
        # Keep per-frame native progress outside the studio logs and bound the runtime.
        try:
            with _metal_slot() as slot, (scratch / "native.log").open("wb") as log:
                subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    pass_fds=(slot.fileno(),),
                    cwd=work,
                    timeout=7200,
                    check=True,
                )
            if not avi.is_file():
                raise RuntimeError("The Metal runtime returned no video.")
            staged = scratch / "take.mp4"
            geometry = f"scale={output_width}:{output_height}:force_original_aspect_ratio=increase,crop={output_width}:{output_height},setsar=1"
            length_args = ["-t", str(duration)]
            if end_reference is not None:
                # Sample the entire 4n+1 window so a duration trim cannot discard the ending.
                src_last, dst_last = frames - 1, output_frames - 1
                select = f"select='eq(n,round(round(n*{dst_last}/{src_last})*{src_last}/{dst_last}))'"
                geometry = f"{select},setpts=N/({fps}*TB),{geometry}"
                length_args = ["-frames:v", str(output_frames)]
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(avi),
                    *length_args,
                    "-vf",
                    geometry,
                    "-an",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:v",
                    "libx264",
                    "-movflags",
                    "+faststart",
                    "-y",
                    str(staged),
                ],
                timeout=120,
                check=True,
                capture_output=True,
            )
        except TimeoutError as exc:
            raise RuntimeError(str(exc)) from None
        except (OSError, subprocess.SubprocessError) as exc:
            status_code = getattr(exc, "returncode", None)
            raise RuntimeError(
                f"Local Metal inference or encoding failed (status {status_code})."
            ) from None
        with staged.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        staged.replace(output_path)
    return {
        "kind": "video",
        "model": status["model"],
        "revision": SOURCE_REVISION,
        "provider": "local",
        "runtime": "stable-diffusion.cpp Metal",
        "runtime_revision": RUNTIME_REVISION,
        "mode": "first_last_frame_to_video"
        if end_reference is not None
        else "image_to_video"
        if reference is not None
        else "text_to_video",
        "seed": seed,
        "steps": steps,
        "cfg_scale": guidance,
        "flow_shift": 3.0,
        "width": output_width,
        "height": output_height,
        "fps": fps,
        "generated_frames": frames,
        "decoder": _decoder(),
        "decoder_revision": manifest[2][1],
        "weight_sha256": [f[4] for f in manifest],
        "sha256": digest,
        **reference_hashes,
        "file": output_path.name,
    }
