import copy
import subprocess
from zipfile import ZipFile

import opentimelineio as otio
import pytest
from PIL import Image

from studio.conform import conform_picture
from studio.domain import NewProject, project_document
from studio.media import export_bundle, render_project


def test_imported_editor_in_point_reaches_render_and_handoff(tmp_path):
    src = tmp_path / "take.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=96x64:r=24:d=2",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=96x64:r=24:d=2",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ],
        check=True,
    )
    d = project_document(
        NewProject(title="Color qualification", template="product", duration=10)
    )
    d["shots"] = d["shots"][:1]
    d["shots"][0].update(duration=10, asset_id="take", voiceover={}, overlay={})
    d["assets"] = [
        {
            "id": "take",
            "name": "take.mp4",
            "media_type": "video/mp4",
            "duration_seconds": 4,
            "rights": "Synthetic test",
            "url": "source",
            "kind": "video",
        }
    ]
    paths = {"take": src}
    archive = export_bundle(d, paths, tmp_path / "before.zip")
    with ZipFile(archive) as z:
        timeline = otio.adapters.read_from_string(
            z.read("project.otio").decode(), adapter_name="otio_json"
        )
    track = timeline.tracks[0]
    track[0].metadata["studio"]["camera_move"] = "pull-back"
    rt = otio.opentime.RationalTime
    track[0].source_range = otio.opentime.TimeRange(rt(48, 24), rt(48, 24))
    track[1].source_range = otio.opentime.TimeRange(rt(95, 24), rt(192, 24))
    edited = conform_picture(copy.deepcopy(d), timeline)
    assert (
        edited["shots"][0]["source_start"] == 2 and edited["shots"][0]["duration"] == 10
    )
    assert edited["shots"][0]["camera_move"] == "pull-back"
    out = tmp_path / "render"
    result = render_project(edited, paths, out, "en", "16:9", "preview")
    with Image.open(out / result["poster"]) as image:
        red, _, blue = image.convert("RGB").getpixel((100, 100))
        assert blue > 180 and red < 60
    track[0].media_reference.target_url = "file:///unrelated.mov"
    with pytest.raises(ValueError, match="External media"):
        conform_picture(d, timeline)
