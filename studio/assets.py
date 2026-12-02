import subprocess
import tempfile
from datetime import date
from pathlib import Path
from zipfile import ZipFile

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import Field

from .domain import Model, asset_refs, identifier
from .storage import Conflict, store

router = APIRouter(prefix="/api/projects/{pid}")
TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".fountain": "text/plain",
    ".srt": "text/plain",
    ".vtt": "text/vtt",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def validate_file(path, mime):
    import json

    if mime.startswith("image/"):
        from PIL import Image

        with Image.open(path) as image:
            if (
                image.width * image.height > 50000000
                or Image.MIME.get(image.format) != mime
            ):
                raise ValueError(
                    "Image dimensions or file type do not match the upload"
                )
            image.verify()
    elif mime.startswith(("audio/", "video/")):
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-format_whitelist",
                "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,wav,mp3,ogg,flac,aiff,aac,avi,mxf,mpeg,mpegts",
                "-show_entries",
                "stream=codec_type:format=duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            timeout=20,
        )
        if result.returncode or mime.split("/")[0] not in [
            s["codec_type"] for s in json.loads(result.stdout).get("streams", [])
        ]:
            raise ValueError("Media stream does not match the uploaded file type")
        duration = json.loads(result.stdout).get("format", {}).get("duration")
        return float(duration) if duration and duration != "N/A" else None
    elif mime.startswith("text/"):
        path.read_text(encoding="utf-8-sig")
    elif mime == "application/pdf":
        with path.open("rb") as f:
            if not f.read(5) == b"%PDF-":
                raise ValueError("Expected a PDF document")
    else:
        with ZipFile(path) as z:
            if z.getinfo("word/document.xml").file_size > 16 * 1024**2:
                raise ValueError("Word document exceeds import limit")


@router.post("/assets", status_code=201)
async def upload(
    pid: str,
    file: UploadFile = File(...),
    kind: str = Form("reference"),
    rights: str = Form(""),
    owner: str = Form(""),
    territory: str = Form(""),
    expiry: date | None = Form(None),
    consent: str = Form(""),
):
    store().project(pid)
    name = Path((file.filename or "").replace("\\", "/")).name[:240]
    suffix = Path(name).suffix.lower()
    mime = TYPES.get(suffix)
    if not mime:
        raise ValueError("Unsupported file format")
    limit = (256 if mime.startswith(("video/", "audio/")) else 24) * 1024**2
    with tempfile.TemporaryDirectory() as tmp:
        file_path = Path(tmp) / ("source" + suffix)
        size = 0
        with file_path.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "Asset exceeds upload limit")
                out.write(chunk)
        try:
            duration = validate_file(file_path, mime)
        except (
            OSError,
            KeyError,
            UnicodeError,
            subprocess.TimeoutExpired,
            ValueError,
        ) as exc:
            raise HTTPException(
                422, "File cannot be read as the selected media type"
            ) from exc
        digest = store().blob(file_path)
    aid = identifier()
    asset = dict(
        id=aid,
        name=name,
        kind=kind,
        rights=rights,
        owner=owner,
        territory=territory,
        expiry=expiry.isoformat() if expiry else None,
        consent=consent,
        source="upload",
        media_type=mime,
        sha256=digest,
        size=size,
        duration_seconds=duration,
        url=f"/api/projects/{pid}/assets/{aid}",
    )
    with store().transaction() as c:
        doc = store().project(pid, c, lock=True)
        doc["assets"].append(asset)
        store().save(c, doc, "Imported " + name, doc["version"])
    return asset


def get_asset(pid, aid):
    for asset in store().project(pid)["assets"]:
        if asset["id"] == aid:
            return asset
    raise KeyError("Asset not found")


@router.get("/assets/{aid}")
def download(pid: str, aid: str):
    a = get_asset(pid, aid)
    return FileResponse(
        store().resolve(a["sha256"]),
        media_type=a["media_type"],
        filename=a["name"],
        content_disposition_type="inline"
        if a["media_type"].startswith(("audio/", "video/", "image/"))
        else "attachment",
    )


class Excerpt(Model):
    start: float = Field(ge=0)
    end: float = Field(gt=0)


@router.post("/assets/{aid}/excerpt", status_code=201)
def create_excerpt(pid: str, aid: str, body: Excerpt):
    from .workers.audio import audio_excerpt

    parent = get_asset(pid, aid)
    if not parent["media_type"].startswith("audio/"):
        raise ValueError("Select an audio asset to create an excerpt")
    db = store()
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "excerpt.wav"
        timing = audio_excerpt(db.resolve(parent["sha256"]), wav, body.start, body.end)
        digest = db.blob(wav)
        size = wav.stat().st_size
    new_id = identifier()
    name = f"{Path(parent['name']).stem[:180]} ({timing['start_seconds']:.3f}–{timing['end_seconds']:.3f}s).wav"
    asset = dict(
        id=new_id,
        name=name,
        kind=parent.get("kind") or "audio",
        source="local-audio-excerpt",
        media_type="audio/wav",
        rights="Unreviewed",
        sha256=digest,
        size=size,
        duration_seconds=timing["duration_seconds"],
        url=f"/api/projects/{pid}/assets/{new_id}",
        provenance={
            "operation": "audio_excerpt",
            "inputs": [aid],
            "source_sha256": parent["sha256"],
            **timing,
        },
    )
    with db.transaction() as c:
        doc = db.project(pid, c, lock=True)
        if not any(
            a["id"] == aid and a["sha256"] == parent["sha256"] for a in doc["assets"]
        ):
            raise Conflict(
                "The source changed during the edit. Reload before trying again."
            )
        doc["assets"].append(asset)
        db.save(c, doc, "Created audio excerpt " + name, doc["version"])
    return asset


class Rights(Model):
    expected_rights_version: int = Field(ge=1)
    rights: str = Field(min_length=1, max_length=4000)
    owner: str = ""
    consent: str = ""
    territory: str = ""
    expiry: date | None = None


@router.patch("/assets/{aid}/rights")
def record_rights(pid: str, aid: str, body: Rights):
    with store().transaction() as c:
        doc = store().project(pid, c, lock=True)
        a = next((a for a in doc["assets"] if a["id"] == aid), None)
        if not a:
            raise KeyError("Asset not found")
        current_version = a.get("rights_version", 1)
        if body.expected_rights_version != current_version:
            raise Conflict(
                "These asset permissions changed. Refresh before editing them."
            )
        a.update(
            body.model_dump(mode="json", exclude={"expected_rights_version"}),
            rights_version=current_version + 1,
        )
        affected = {
            frame for frame in ("16:9", "9:16") if aid in asset_refs(doc, frame)
        }
        approvals = []
        for record in doc["approvals"]:
            if record["stage"] != "final" or not affected:
                approvals.append(record)
            elif record.get("aspect"):
                if record["aspect"] not in affected:
                    approvals.append(record)
            else:
                approvals.extend(
                    dict(record, aspect=frame)
                    for frame in ("16:9", "9:16")
                    if frame not in affected
                )
        doc["approvals"] = approvals
        store().save(c, doc, "Updated asset rights", doc["version"])
        return a


class Inspect(Model):
    instruction: str = Field(default="", max_length=4000)


@router.post("/assets/{aid}/inspect")
def inspect(pid: str, aid: str, body: Inspect):
    from .providers import inspect_asset

    a = get_asset(pid, aid)
    p = store().resolve(a["sha256"])
    typ = a["media_type"]
    if typ.startswith("text/"):
        result = p.read_text(encoding="utf-8-sig")
    elif typ == "application/pdf":
        from pypdf import PdfReader

        result = "\n".join(
            (page.extract_text() or "") for page in PdfReader(p).pages[:80]
        )
    elif a["name"].lower().endswith(".docx"):
        from defusedxml.ElementTree import fromstring

        with ZipFile(p) as z:
            xml = fromstring(z.read("word/document.xml"))
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        result = "\n".join(
            "".join(el.text or "" for el in row.iter(ns + "t"))
            for row in xml.iter(ns + "p")
        )
    else:
        return inspect_asset(p, typ, body.instruction)
    return {
        "text": result[:100000],
        "method": "document extraction",
        "scope": "Up to 80 PDF pages and 100000 characters",
    }
