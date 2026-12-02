"""Import frame-accurate editorial cuts against project-owned source media."""

import copy
from pathlib import Path
from urllib.parse import unquote

import opentimelineio as otio
from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from .domain import apply_changes, identifier, picture_for
from .storage import Conflict, store

router = APIRouter()


def conform_picture(doc, timeline):
    if not isinstance(timeline, otio.schema.Timeline):
        raise ValueError("Choose an exported OTIO timeline")
    aspect = timeline.metadata.get("studio", {}).get("aspect")
    if aspect not in {None, "16:9", "9:16"}:
        raise ValueError("Unsupported editorial frame")
    tracks = [
        t
        for t in timeline.tracks
        if t.name == "Picture" and t.kind == otio.schema.TrackKind.Video
    ]
    if len(tracks) != 1:
        raise ValueError("The interchange requires one track named Picture")
    originals = {s["id"]: s for s in doc["shots"]}
    names = {
        a["id"]: f"assets/{i + 1:05d}{Path(a['name']).suffix.lower()}"
        for i, a in enumerate(doc["assets"])
    }
    grouped = {}
    shots = []
    previous_url = None
    prior_source_id = None
    for item in tracks[0]:
        if (
            not isinstance(item, otio.schema.Clip)
            or item.source_range is None
            or not isinstance(item.media_reference, otio.schema.ExternalReference)
        ):
            raise ValueError(
                "Picture supports cuts to known source media; flatten transitions and gaps first"
            )
        meta = item.metadata.get("studio", {})
        source_id = meta.get("shot_id")
        url = unquote(item.media_reference.target_url)
        length = item.source_range.duration.to_seconds()
        if length <= 0:
            raise ValueError("Empty or negative editorial clip")
        if item.effects:
            if (
                shots
                and len(item.effects) == 1
                and isinstance(item.effects[0], otio.schema.FreezeFrame)
                and meta.get("hold_of") == prior_source_id
                and url == previous_url
            ):
                shots[-1]["duration"] += length
                continue
            raise ValueError("Unsupported editorial effect; render it to a take first")
        if source_id not in originals:
            raise ValueError(
                "The cut contains an unknown shot. Keep studio metadata during editorial exchange."
            )
        s = copy.deepcopy(originals[source_id])
        if "camera_move" in meta:
            s["camera_move"] = meta["camera_move"]
        media_id = picture_for(s, aspect) or s.get("keyframe_id")
        expected = names.get(media_id)
        if expected is None:
            index = next(
                i
                for i, original in enumerate(doc["shots"])
                if original["id"] == source_id
            )
            expected = f"editorial/board-{'9x16-' if aspect == '9:16' else ''}{index + 1:04d}.png"
        if url != expected:
            raise ValueError(
                "External media does not match the shot. Import replacement media into the studio first."
            )
        start = item.source_range.start_time.to_seconds()
        if start < 0:
            raise ValueError("Negative source in point")
        asset = next((a for a in doc["assets"] if a["id"] == media_id), {})
        is_video = asset.get("media_type", "").startswith("video/")
        if (
            is_video
            and asset.get("duration_seconds") is not None
            and start >= asset["duration_seconds"]
        ):
            raise ValueError("Trim starts outside source media")
        if source_id in grouped:
            s["id"] = identifier()
        s.update(
            title=item.name or s["title"],
            source_start=start if is_video else s.get("source_start", 0),
            duration=length,
        )
        grouped.setdefault(source_id, []).append(s["id"])
        shots.append(s)
        previous_url = url
        prior_source_id = source_id
    if not shots or abs(sum(s["duration"] for s in shots) - doc["duration"]) > 0.02:
        raise ValueError(
            "The picture track must add up to the project's target runtime"
        )
    production = copy.deepcopy(doc["production"])
    for unit in production["units"]:
        unit["shot_ids"] = [
            new for old in unit["shot_ids"] for new in grouped.get(old, [])
        ]
    return apply_changes(doc, {"shots": shots, "production": production})


@router.post("/api/projects/{pid}/timeline/import")
async def import_picture(
    pid: str, file: UploadFile = File(...), version: int = Form(...)
):
    raw = await file.read(16 * 1024**2 + 1)
    if len(raw) > 16 * 1024**2:
        raise HTTPException(413, "Timeline exceeds 16 MiB")
    try:
        timeline = otio.adapters.read_from_string(
            raw.decode("utf-8"), adapter_name="otio_json"
        )
    except Exception as exc:
        raise ValueError("Invalid OTIO JSON timeline") from exc
    with store().transaction() as c:
        doc = store().project(pid, c, lock=True)
        if doc["version"] != version:
            raise Conflict("Project changed. Reload before conforming the edit.")
        return store().save(
            c,
            conform_picture(doc, timeline),
            "Conformed imported picture edit",
            version,
        )
