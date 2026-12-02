"""Restore a portable studio bundle as a new project, verifying every file first."""

import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, File, HTTPException, UploadFile

from .assets import TYPES, validate_file
from .domain import Document, identifier
from .storage import store

router = APIRouter()
CHUNK = 1024 * 1024


@router.post("/api/archives/restore", status_code=201)
async def restore_archive(file: UploadFile = File(...)):
    maximum = int(os.getenv("STUDIO_ARCHIVE_MAX_BYTES", str(2 * 1024**3)))
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "project.zip"
        length = 0
        with archive.open("wb") as target:
            while chunk := await file.read(CHUNK):
                length += len(chunk)
                if length > maximum:
                    raise HTTPException(413, "Archive exceeds the configured limit")
                target.write(chunk)
        try:
            with ZipFile(archive) as z:
                infos = z.infolist()
                names = {i.filename for i in infos}
                if (
                    len(infos) > 50000
                    or len(names) != len(infos)
                    or sum(i.file_size for i in infos) > maximum
                ):
                    raise ValueError(
                        "Archive file count, size, or duplicate entries are invalid"
                    )
                for i in infos:
                    name = PurePosixPath(i.filename)
                    if (
                        name.is_absolute()
                        or ".." in name.parts
                        or "\\" in i.filename
                        or stat.S_ISLNK(i.external_attr >> 16)
                    ):
                        raise ValueError("Unsafe archive entry")
                limits = {"project.json": 32 * CHUNK, "checksums.json": 12 * CHUNK}
                for key, limit in limits.items():
                    if key not in names or z.getinfo(key).file_size > limit:
                        raise ValueError("Missing or oversized project metadata")
                checks = json.loads(z.read("checksums.json"))
                if not isinstance(checks, dict) or set(checks) != names - {
                    "checksums.json"
                }:
                    raise ValueError("Checksum index does not match archive entries")
                for name, expected in checks.items():
                    with z.open(name) as src:
                        if hashlib.file_digest(src, "sha256").hexdigest() != expected:
                            raise ValueError("Archive checksum mismatch")
                doc = json.loads(z.read("project.json"))
                doc.pop("deliverables", None)
                pid = identifier()
                doc.update(id=pid, version=1, approvals=[], budget_usd=0)
                if len({a["id"] for a in doc["assets"]}) != len(doc["assets"]):
                    raise ValueError("Duplicate archived asset")
                for a in doc["assets"]:
                    member = a["url"]
                    if (
                        not isinstance(member, str)
                        or not re.fullmatch(r"assets/\d{5,8}\.[a-z0-9]{1,10}", member)
                        or member not in checks
                    ):
                        raise ValueError("Invalid archived asset path")
                    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", a["id"]):
                        raise ValueError("Invalid archived asset ID")
                    suffix = Path(member).suffix
                    if (
                        suffix not in TYPES
                        or a["media_type"] != TYPES[suffix]
                        or (a.get("sha256") and a["sha256"] != checks[member])
                    ):
                        raise ValueError("Invalid archived asset type or hash")
                    target = Path(tmp) / ("input" + suffix)
                    with z.open(member) as src, target.open("wb") as out:
                        while chunk := src.read(CHUNK):
                            out.write(chunk)
                    validate_file(target, TYPES[suffix])
                    a.update(
                        sha256=store().blob(target),
                        url=f"/api/projects/{pid}/assets/{a['id']}",
                    )
                normalized = Document.model_validate(doc).model_dump()
        except (
            BadZipFile,
            KeyError,
            TypeError,
            AttributeError,
            OSError,
            IndexError,
            RuntimeError,
        ) as exc:
            raise ValueError("Invalid studio archive") from exc
    with store().transaction() as c:
        return store().save(c, normalized, "Imported verified production archive")
