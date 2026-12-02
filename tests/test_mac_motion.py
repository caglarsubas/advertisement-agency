import os
import hashlib
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from studio.workers import mac_motion


def test_metal_requires_complete_local_install(monkeypatch, tmp_path):
    monkeypatch.setattr(mac_motion.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(mac_motion.platform, "machine", lambda: "arm64")
    monkeypatch.setenv("STUDIO_WAN_METAL_DIR", str(tmp_path))
    monkeypatch.setenv("STUDIO_SD_CLI", "echo")
    assert mac_motion.capability()["configured"] is False


@pytest.mark.parametrize(
    "start,end,mode",
    [
        (False, False, "text_to_video"),
        (True, False, "image_to_video"),
        (True, True, "first_last_frame_to_video"),
    ],
)
@pytest.mark.parametrize("decoder", ["full", "fast"])
def test_conditional_wan_uses_model_and_atomic_output(
    monkeypatch, tmp_path, start, end, mode, decoder
):
    from studio.workers.inference import generate_local

    monkeypatch.setenv("STUDIO_WAN_METAL_LOCK_FILE", str(tmp_path / "slot.lock"))
    monkeypatch.setenv("STUDIO_WAN_METAL_DECODER", decoder)
    monkeypatch.setenv("STUDIO_WAN_METAL_WIDTH", "640")
    monkeypatch.setenv("STUDIO_WAN_METAL_DIR", str(tmp_path))
    monkeypatch.setenv("STUDIO_SD_CLI", "echo")
    monkeypatch.setattr(
        mac_motion, "capability", lambda: {"configured": True, "model": "test Wan"}
    )
    monkeypatch.setattr(mac_motion, "_verified", lambda *args: True)
    for p in mac_motion._files(tmp_path):
        p.touch()
    image = tmp_path / "input.png"
    Image.new("RGB", (60, 40), "white").save(image)
    last_image = tmp_path / "last.png"
    Image.new("RGB", (60, 40), "blue").save(last_image)
    output = tmp_path / "sample.mp4"
    cmds = []

    def run(cmd, **kwargs):
        if "--version" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="stable-diffusion.cpp 77b72a2", stderr=""
            )
        cmds.append(cmd)
        if "-M" in cmd:
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"MJPEG")
            assert ("-i" in cmd) == start
            assert ("--end-img" in cmd) == end
            assert ("--taesd" in cmd) == (decoder == "fast")
            assert ("--temporal-tiling" in cmd) == (decoder == "full")
            assert kwargs["pass_fds"]
            if start:
                with Image.open(cmd[cmd.index("-i") + 1]) as first:
                    assert first.size == (352, 640)
            if end:
                with Image.open(cmd[cmd.index("--end-img") + 1]) as last:
                    assert last.size == (352, 640)
                    assert last.getpixel((0, 0)) == (0, 0, 255)
        else:
            Path(cmd[-1]).write_bytes(b"mocked video")
            assert not output.exists()
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", run)
    result = generate_local(
        "video",
        "Move light.",
        output,
        reference=image if start else None,
        end_reference=last_image if end else None,
        aspect="9:16",
        duration=1.5,
        seed=10,
    )
    assert result["mode"] == mode
    if end:
        assert (
            result["end_reference_sha256"]
            == hashlib.sha256(last_image.read_bytes()).hexdigest()
        )
        assert (
            result["reference_sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()
        )
    assert result["generated_frames"] == 25
    assert (result["width"], result["height"]) == (360, 640)
    assert len(cmds) == 2 and output.exists() and len(result["sha256"]) == 64


def test_endpoint_cannot_be_silently_ignored(monkeypatch, tmp_path):
    from studio.workers.inference import generate_local

    monkeypatch.delenv("STUDIO_WAN_METAL_DIR", raising=False)
    start, end = tmp_path / "start.png", tmp_path / "end.png"
    with pytest.raises(ValueError, match="starting image"):
        generate_local("video", "Transfer", tmp_path / "out.mp4", end_reference=end)
    with pytest.raises(ValueError, match="Metal"):
        generate_local(
            "video",
            "Transfer",
            tmp_path / "out.mp4",
            reference=start,
            end_reference=end,
        )


def test_foreign_runtime_rejected(monkeypatch):
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess([], 0, "other", ""),
    )
    with pytest.raises(ValueError, match="pinned"):
        mac_motion._check_runtime("sd-cli")


def test_native_child_keeps_exclusive_slot_after_host_crash(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_WAN_METAL_LOCK_FILE", str(tmp_path / "slot.lock"))
    # Simulate the Python host dying immediately after it launches a native child.
    program = """
import os, subprocess, sys
from studio.workers.mac_motion import _metal_slot
with _metal_slot(1) as slot:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], pass_fds=(slot.fileno(),),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(child.pid, flush=True)
    os._exit(0)
"""
    worker = subprocess.run(
        [sys.executable, "-c", program],
        check=True,
        capture_output=True,
        text=True,
        timeout=4,
    )
    native_pid = int(worker.stdout.strip())
    try:
        with pytest.raises(TimeoutError):
            with mac_motion._metal_slot(0.05):
                pass
    finally:
        os.kill(native_pid, signal.SIGTERM)
    with mac_motion._metal_slot(3):
        pass
