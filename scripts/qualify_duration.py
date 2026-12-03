"""Exercise real-timecode picture and sound assembly using synthetic stills."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.domain import NewProject, identifier, project_document
from studio.media import render_project


def check(seconds):
    fmt = (
        "ad"
        if seconds <= 60
        else "short"
        if seconds <= 300
        else "series"
        if seconds <= 2700
        else "film"
    )
    doc = project_document(
        NewProject(
            title="Synthetic runtime qualification", format=fmt, duration=seconds
        )
    )
    with tempfile.TemporaryDirectory(prefix="studio-capacity-") as tmp:
        work = Path(tmp)
        paths = {}
        # Changing the picture at two cut points exercises assembly across boundaries.
        for i, color in enumerate(["#33554a", "#e9dbbd", "#8d635e"]):
            aid = identifier()
            path = work / f"slate-{i}.png"
            Image.new("RGB", (640, 360), color).save(path)
            paths[aid] = path
            doc["assets"].append(
                dict(
                    id=aid,
                    name=path.name,
                    media_type="image/png",
                    rights="Synthetic test",
                )
            )
            doc["shots"].append(
                dict(
                    id=identifier(),
                    title=f"Slate {i + 1}",
                    description="",
                    duration=seconds / 3,
                    voiceover={},
                    overlay={},
                    approved=True,
                    asset_id=aid,
                )
            )
        start = time.monotonic()
        result = render_project(
            doc, paths, work / "cut", "en", "16:9", "preview", {"fps": 24}
        )
        path = work / "cut" / result["video"]
        probe = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type,width,height,nb_frames:format=duration",
                    "-of",
                    "json",
                    str(path),
                ]
            )
        )
        frames = int(
            next(s for s in probe["streams"] if s["codec_type"] == "video")["nb_frames"]
        )
        assert (
            frames == seconds * 24
            and abs(float(probe["format"]["duration"]) - seconds) < 0.06
        )
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        return dict(
            runtime_seconds=seconds,
            frames=frames,
            elapsed_seconds=round(time.monotonic() - start, 2),
            sha256=digest,
            qualification="Synthetic three-shot proxy conform; creative and buyer review outstanding",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("seconds", type=int, nargs="+")
    args = parser.parse_args()
    for seconds in args.seconds:
        print(json.dumps(check(seconds)), flush=True)
