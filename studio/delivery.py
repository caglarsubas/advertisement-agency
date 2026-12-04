import hashlib
import html
import mimetypes
import secrets
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import Field, model_validator
from sqlalchemy import select
from starlette.background import BackgroundTask

from .domain import ASPECT, LANG, Model, check_voice_consent, cleared_snapshot, quality
from .ingredients import describes_handoff, generation_inputs
from .jobs import JOB_KINDS, enqueue, mark, public_job
from .registry import generation_checks
from .repair_evidence import TECHNICAL, defects_for_shot, repair_view, source_feedback
from .series import project_context, snapshot
from .storage import Conflict, materialize, now, records, revisions, store

router = APIRouter()
base = "/api/projects/{pid}"


class RenderSettings(Model):
    preview_height: Literal[360, 720, 1080] = 360
    require_video_takes: bool = False
    fps: Literal[24, 25, 30] = 25
    codec: Literal["h264", "prores"] = "h264"
    clean: bool = False
    keep_clip_audio: bool = True
    burn_captions: bool = False
    target_lufs: float = Field(default=-16, ge=-36, le=-9)
    true_peak: float = Field(default=-1, ge=-9, le=0)


class Render(Model):
    language: LANG = "en"
    aspect: ASPECT = "16:9"
    mode: Literal["preview", "master"] = "preview"
    profile: Literal["social", "tv-review", "clean"] = "social"
    settings: RenderSettings | None = None
    version: int | None = Field(default=None, ge=1)
    cut_id: str | None = None


class Generate(Model):
    kind: Literal["image", "video", "voice"]
    language: LANG = "en"
    aspect: ASPECT = "16:9"
    seed: int = Field(default=42, ge=0, le=2147483647)
    prompt: str = Field(default="", max_length=6000)
    reference_id: str | None = None
    end_reference_id: str | None = None
    region: tuple[float, float, float, float] | None = None

    @model_validator(mode="after")
    def validate_conditioning(self):
        if self.end_reference_id is not None and (
            self.kind != "video" or not self.end_reference_id.strip()
        ):
            raise ValueError(
                "An end frame must be an image reference for a video take."
            )
        if self.region:
            left, top, right, bottom = self.region
            if (
                self.kind != "image"
                or not self.reference_id
                or not (0 <= left < right <= 1 and 0 <= top < bottom <= 1)
            ):
                raise ValueError(
                    "An image region needs an image reference and ordered bounds between zero and one"
                )
        return self


class ConfirmedFinding(Model):
    category: Literal[
        "anatomy",
        "contact",
        "object_continuity",
        "motion",
        "scene_continuity",
        "action",
        "luminance_flash",
        "freeze",
        "temporal_jump",
        "contrast_rebound",
    ]
    start_frame: int = Field(ge=0, lt=1200)
    end_frame: int = Field(ge=0, lt=1200)
    description: str = Field(min_length=4, max_length=600, pattern=r"\S")
    severity: Literal["critical", "major", "minor"] = "major"


class RepairLoop(Model):
    version: int = Field(ge=1)
    source_asset_id: str | None = None
    corrected_opening_id: str | None = None
    action_review: Literal["auto", "handoff", "general"] = "auto"
    aspect: ASPECT = "16:9"
    language: LANG = "en"
    mode: Literal["visual", "technical"] = "visual"
    instruction: str = Field(default="", max_length=3000)
    region: tuple[float, float, float, float] | None = None
    seed: int = Field(default=42, ge=0, lt=2**31)
    max_iterations: int = Field(default=10, ge=1, le=10)
    target_reduction: float = Field(default=0.5, gt=0, le=1)
    confirmed_findings: list[ConfirmedFinding] = Field(
        default_factory=list, max_length=12
    )

    @model_validator(mode="after")
    def ordered_region(self):
        if self.mode == "technical" and self.action_review == "handoff":
            raise ValueError("A handoff needs visual review.")
        for issue in self.confirmed_findings:
            if not self.source_asset_id or issue.start_frame > issue.end_frame:
                raise ValueError(
                    "Bind each known defect to an existing take and an ordered frame interval."
                )
            if self.mode == "technical" and issue.category not in TECHNICAL:
                raise ValueError(
                    "Use visual review for a known performance or continuity defect."
                )
        if self.region:
            left, top, right, bottom = self.region
            if self.mode != "visual" or not (
                0 <= left < right <= 1 and 0 <= top < bottom <= 1
            ):
                raise ValueError(
                    "Choose an ordered visual review region between zero and one."
                )
        return self


@router.post(base + "/shots/{sid}/repair-loop", status_code=202)
def repair_loop(pid: str, sid: str, body: RepairLoop):
    series_context = project_context(pid)
    with store().transaction() as c:
        doc = store().project(pid, c, lock=True)
        if doc["version"] != body.version:
            raise Conflict("Reload the shot before starting a repair loop.")
        shot = next((s for s in doc["shots"] if s["id"] == sid), None)
        if not shot:
            raise KeyError("Shot not found")
        if body.language not in doc["languages"]:
            raise ValueError("Choose a project language.")
        if body.corrected_opening_id is not None and (
            not body.source_asset_id
            or body.mode != "visual"
            or not any(
                a["id"] == body.corrected_opening_id
                and a["media_type"].startswith("image/")
                for a in doc["assets"]
            )
        ):
            raise ValueError(
                "A corrected opening needs an existing video, a project image and visual review."
            )
        notes = []
        confirmed = [issue.model_dump() for issue in body.confirmed_findings]
        if body.source_asset_id is not None:
            asset = next(
                (a for a in doc["assets"] if a["id"] == body.source_asset_id), None
            )
            if not asset or not asset["media_type"].startswith("video/"):
                raise ValueError(
                    "Choose a video from this project as the starting take."
                )
            if (asset.get("duration_seconds") or 0) > 15.001:
                raise ValueError("Choose a single take up to 15 seconds.")
            notes, confirmed = source_feedback(c, doc, sid, asset, body.mode, confirmed)
        elif shot["duration"] > 15 or not all(
            s.strip() for s in (doc["brief"], doc["script"], shot["description"])
        ):
            raise ValueError(
                "New motion needs a brief, script and directed shot up to 15 seconds."
            )
        inputs = generation_inputs(
            doc,
            shot,
            "video",
            body.language,
            body.aspect,
            series_context=series_context,
        )
        params = dict(
            body.model_dump(mode="json", exclude={"version", "confirmed_findings"}),
            confirmed_findings=confirmed,
            review_handoff=body.mode == "visual"
            and (
                body.action_review == "handoff"
                or (
                    body.action_review == "auto"
                    and describes_handoff(shot, body.instruction)
                )
            ),
            shot_id=sid,
            ingredients=inputs,
            editorial_notes=notes,
        )
        active = c.execute(
            select(records).where(
                records.c.project_id == pid,
                records.c.kind == "repair-loop",
                records.c.state.in_(["queued", "running"]),
            )
        ).mappings()
        for job in active:
            if (
                job["data"]["version"] == doc["version"]
                and job["data"]["params"] == params
            ):
                return public_job(job)
        return enqueue(c, doc, "repair-loop", params)


@router.get("/api/local-models")
def local_models():
    from .workers.inference import local_capabilities

    return local_capabilities()


@router.post(base + "/shots/{sid}/generate", status_code=202)
def generate(pid: str, sid: str, body: Generate):
    from .workers.inference import local_capabilities

    series_context = project_context(pid)
    with store().transaction() as c:
        doc = store().project(pid, c)
        shot = next((s for s in doc["shots"] if s["id"] == sid), None)
        if not shot:
            raise KeyError("Shot not found")
        if body.reference_id and not any(
            a["id"] == body.reference_id
            and a["media_type"].startswith(
                ("audio/" if body.kind == "voice" else "image/")
            )
            for a in doc["assets"]
        ):
            raise ValueError("Choose a reference of the correct media type")
        if body.kind == "voice" and body.reference_id:
            check_voice_consent(doc, body.reference_id)
        if body.kind == "video" and (
            not doc["brief"].strip()
            or not doc["script"].strip()
            or not shot["description"].strip()
        ):
            raise ValueError(
                "Complete the brief, screenplay and shot direction before generating motion"
            )
        caps = local_capabilities()[body.kind]
        if not caps["configured"]:
            raise HTTPException(503, caps.get("reason") or "Local model unavailable")
        if body.end_reference_id and "first_last_frame_to_video" not in caps.get(
            "capabilities", []
        ):
            raise ValueError(
                "End-frame conditioning requires the local Metal Wan worker."
            )
        inputs = generation_inputs(
            doc,
            shot,
            body.kind,
            body.language,
            body.aspect,
            body.prompt,
            body.reference_id,
            series_context,
            end_reference=body.end_reference_id,
        )
        return enqueue(
            c,
            doc,
            "generation",
            dict(body.model_dump(), shot_id=sid, ingredients=inputs),
        )


@router.post(base + "/renders", status_code=202)
def render(pid: str, body: Render):
    with store().transaction() as c:
        doc = snapshot(c, pid, body.version, body.cut_id)
        if body.language not in doc["languages"]:
            raise ValueError("Choose a project language")
        qc = quality(doc)
        if not next(q for q in qc["checks"] if q["id"] == "duration")["ok"]:
            raise ValueError(
                "Shot durations must total project runtime before rendering"
            )
        if body.mode == "master":
            current = store().project(pid, c)
            qc = quality(
                cleared_snapshot(doc, current, body.aspect), body.language, body.aspect
            )
            issues = [
                check["label"] for check in qc["checks"] if not check["ok"]
            ] + generation_checks(doc, c, aspect=body.aspect)
            if body.profile == "tv-review" and not (
                doc["delivery_spec"].strip()
                or doc.get("delivery", {}).get(body.aspect, {}).get("recipient_profile")
            ):
                issues.append("Named outlet and delivery specification")
            if (
                doc["format"] == "ad"
                and doc.get("ad_review", {}).get("realistic_digital_character")
                and (body.profile == "clean" or body.settings and body.settings.clean)
            ):
                issues.append("Visible digital-character disclosure")
            if issues:
                raise ValueError("Master requires: " + ", ".join(issues))
        return enqueue(
            c,
            doc,
            "render",
            body.model_dump(exclude={"version", "cut_id"}, exclude_unset=True)
            | {
                "profile": body.profile,
                "mode": body.mode,
                "aspect": body.aspect,
                "language": body.language,
            },
        )


def job_row(c, pid, jid):
    row = store().lookup(c, pid, jid)
    if row["kind"] not in JOB_KINDS:
        raise KeyError("Job not found")
    return row


@router.get(base + "/renders/{jid}")
@router.get(base + "/jobs/{jid}")
def job(pid: str, jid: str):
    with store().engine.connect() as c:
        row = job_row(c, pid, jid)
        view = public_job(row)
        if row["kind"] == "repair-loop":
            return repair_view(view, row, defects_for_shot(c, pid, view["shot_id"]))
        return view


@router.get(base + "/jobs")
def jobs(
    pid: str,
    kind: Literal["render", "generation", "repair-loop"] | None = None,
    shot_id: str | None = None,
):
    with store().engine.connect() as c:
        store().project(pid, c)
        rows = c.execute(
            select(records)
            .where(
                records.c.project_id == pid,
                records.c.kind.in_([kind] if kind else JOB_KINDS),
            )
            .order_by(records.c.timestamp.desc())
        ).mappings()
        defects = (
            defects_for_shot(c, pid, shot_id) if kind in (None, "repair-loop") else []
        )
        return [
            repair_view(public_job(r), r, defects)
            for r in rows
            if shot_id is None or r["data"]["params"].get("shot_id") == shot_id
        ]


@router.post(base + "/jobs/{jid}/cancel")
def cancel(pid: str, jid: str):
    with store().transaction() as c:
        row = store().lookup(c, pid, jid, lock=True)
        if row["kind"] not in JOB_KINDS or row["state"] not in {
            "queued",
            "running",
        }:
            raise Conflict("Only active jobs can be cancelled")
        mark(c, row, "cancelled", row["data"])
        return {"id": jid, "status": "cancelled"}


@router.post(base + "/jobs/{jid}/retry-review", status_code=202)
def retry_review(pid: str, jid: str):
    with store().transaction() as c:
        row = store().lookup(c, pid, jid, "repair-loop", lock=True)
        if not public_job(row)["can_retry_review"]:
            raise Conflict(
                "Only a failed review with a saved candidate can be resumed."
            )
        data = dict(row["data"])
        for key in ("owner", "lease", "error"):
            data.pop(key, None)
        data["loop"]["pending"].pop("review_retries", None)
        mark(c, row, "queued", data)
        return public_job(store().lookup(c, pid, jid))


def output(row, key):
    obj = row["data"].get("outputs", {}).get(key)
    if not obj or (
        row["state"] != "completed"
        and row["kind"] != "repair-loop"
        and not (row["state"] == "failed" and key == "qc_report")
    ):
        raise KeyError("Output not found")
    return FileResponse(
        store().resolve(obj["sha256"]),
        filename=obj["name"],
        media_type=mimetypes.guess_type(obj["name"])[0] or "application/octet-stream",
        content_disposition_type="inline"
        if key in {"video", "best_video"}
        or (row["kind"] == "repair-loop" and key.startswith("take_"))
        else "attachment",
    )


@router.get(base + "/jobs/{jid}/files/{key}")
def download(pid: str, jid: str, key: str):
    with store().engine.connect() as c:
        row = job_row(c, pid, jid)
        if (
            key == "best_video"
            and row["kind"] == "repair-loop"
            and row["data"].get("result")
        ):
            job = repair_view(
                public_job(row),
                row,
                defects_for_shot(c, pid, row["data"]["params"]["shot_id"]),
            )
            key = f"take_{job['result']['output_iteration']}"
        return output(row, key)


@router.get(base + "/bundle")
def bundle(
    pid: str,
    version: int | None = None,
    cut_id: str | None = None,
    aspect: ASPECT = "16:9",
):
    from .media import export_bundle

    with store().engine.connect() as c:
        doc = snapshot(c, pid, version, cut_id)
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
        path = Path(tmp.name)
    try:
        with materialize(doc) as paths:
            export_bundle(doc, paths, path, aspect=aspect)
        return FileResponse(
            path,
            filename=f"studio-{pid[:8]}-v{doc['version']}.zip",
            media_type="application/zip",
            background=BackgroundTask(path.unlink, missing_ok=True),
        )
    except BaseException:
        path.unlink(missing_ok=True)
        raise


class Invitation(Model):
    label: str = Field(min_length=1, max_length=160)
    days: int = Field(default=7, ge=1, le=30)
    job_id: str | None = None


@router.post(base + "/reviews", status_code=201)
def invite(pid: str, body: Invitation):
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with store().transaction() as c:
        doc = store().project(pid, c)
        jid = body.job_id
        if jid:
            row = store().lookup(c, pid, jid, "render")
            if row["state"] != "completed":
                raise ValueError("Choose a completed render")
            version = row["data"]["version"]
        else:
            version = doc["version"]
        data = dict(
            label=body.label,
            version=version,
            expires=(date.today() + timedelta(days=body.days)).isoformat(),
            job_id=jid,
        )
        store().add_record(c, pid, "review", "open", data, digest)
    return dict(data, id=digest, url=f"/review/{token}")


@router.get(base + "/reviews")
def reviews(pid: str):
    with store().engine.connect() as c:
        store().project(pid, c)
        rows = c.execute(
            select(records)
            .where(records.c.project_id == pid, records.c.kind == "review")
            .order_by(records.c.timestamp.desc())
        ).mappings()
        return [dict(r["data"], id=r["id"], status=r["state"]) for r in rows]


@router.delete(base + "/reviews/{rid}")
def revoke(pid: str, rid: str):
    with store().transaction() as c:
        row = store().lookup(c, pid, rid, "review", lock=True)
        mark(c, row, "revoked", row["data"])
    return {"status": "revoked"}


def review_row(c, token, lock=False):
    query = select(records).where(
        records.c.id == hashlib.sha256(token.encode()).hexdigest(),
        records.c.kind == "review",
    )
    r = c.execute(query.with_for_update() if lock else query).mappings().first()
    if (
        not r
        or r["state"] == "revoked"
        or r["data"]["expires"] < date.today().isoformat()
    ):
        raise HTTPException(404, "Review invitation unavailable")
    return r


@router.get("/review/{token}", response_class=HTMLResponse)
def review(token: str):
    e = html.escape
    with store().engine.connect() as c:
        row = review_row(c, token)
        data = row["data"]
        doc = c.execute(
            select(revisions.c.doc).where(
                revisions.c.project_id == row["project_id"],
                revisions.c.version == data["version"],
            )
        ).scalar_one()
    video = (
        f'<video src="/review/{token}/video" controls playsinline></video>'
        if data["job_id"]
        else ""
    )
    form = '<form method="post"><label>Your name <input name="reviewer" required maxlength="160"></label><label>Review notes <textarea name="notes" maxlength="10000"></textarea></label><button name="decision" value="approved">Approve revision</button> <button name="decision" value="changes">Request changes</button></form>'
    shots = "".join(
        f"<li><strong>{e(s['title'])}</strong> · {s['duration']:g}s<br>{e(s['description'])}</li>"
        for s in doc["shots"]
    )
    html_doc = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Production review</title><style>body{{font:17px/1.5 system-ui;color:#201d19;background:#f5f2eb;max-width:48rem;margin:3rem auto;padding:0 1.5rem}}video,textarea{{width:100%}}label,input,textarea{{display:block}}label,li{{margin:1rem 0}}pre{{white-space:pre-wrap}}button,input,textarea{{font:inherit;padding:.5rem}}</style>
<main><small>Production review · revision {doc["version"]}</small><h1>{e(doc["title"])}</h1>{video}<p>{e(doc["brief"])}</p><h2>Script</h2><pre>{e(doc["script"])}</pre><h2>Shots</h2><ol>{shots}</ol>{form if row["state"] == "open" else "<p>Review recorded.</p>"}</main></html>"""
    return HTMLResponse(
        html_doc, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"}
    )


@router.get("/review/{token}/video")
def review_video(token: str):
    with store().engine.connect() as c:
        r = review_row(c, token)
        return output(
            store().lookup(c, r["project_id"], r["data"]["job_id"], "render"), "video"
        )


@router.post("/review/{token}", response_class=HTMLResponse)
def feedback(
    token: str,
    decision: Literal["approved", "changes"] = Form(...),
    reviewer: str = Form(..., min_length=1, max_length=160),
    notes: str = Form("", max_length=10000),
):
    with store().transaction() as c:
        row = review_row(c, token, True)
        if row["state"] != "open":
            raise Conflict("Review already recorded")
        mark(
            c,
            row,
            decision,
            dict(row["data"], reviewer=reviewer, notes=notes, reviewed_at=now()),
        )
    return "<main><h1>Review recorded</h1><p>The production team can now see your feedback.</p></main>"
