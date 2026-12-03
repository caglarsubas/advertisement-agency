"""Optional, explicitly authorized xAI text-to-video. Only collection is retryable."""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import func, insert, select, update

from .assets import validate_file
from .domain import ASPECT, Model, identifier
from .providers import _enabled, _secret
from .providers.connectors import ROUTES
from .storage import Conflict, records, spend, store

router = APIRouter(tags=["Optional hosted motion"])
base = "/api/projects/{pid}/premium-motion"
BASE_URL = "https://api.x.ai/v1/videos"
MODELS = ("grok-imagine-video-1.5", "grok-imagine-video-1.5-lite")
MAX_MEDIA = 256 * 1024 * 1024
KIND = "premium_motion"


class QuoteRequest(Model):
    request_id: UUID
    version: int = Field(ge=1)
    shot_id: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    duration: int = Field(ge=1, le=15)
    aspect: ASPECT


class Authorization(Model):
    authorized_cost_usd: float = Field(gt=0, le=10000)


def _config():
    if os.getenv("STUDIO_XAI_MOTION_ENABLED") != "1" or not _enabled(ROUTES["xai"]):
        raise ValueError("Hosted xAI motion is disabled on this studio.")
    try:
        model, price = os.environ["STUDIO_XAI_MOTION_PRICING"].split(",")
        rate = Decimal(price.strip())
        if (
            model not in MODELS
            or not rate.is_finite()
            or not Decimal("0.000001") <= rate <= 500
        ):
            raise ValueError()
    except (InvalidOperation, KeyError, ValueError):
        raise ValueError(
            "Configure STUDIO_XAI_MOTION_PRICING as model,all-in USD per output second for 720p text-to-video."
        ) from None
    return model, rate, _secret(ROUTES["xai"])


@router.get("/api/premium-motion")
def configuration():
    try:
        model, rate, _ = _config()
        return {
            "configured": True,
            "model": model,
            "usd_per_second": float(rate),
            "resolution": "720p",
        }
    except (ValueError, OSError) as exc:
        return {"configured": False, "reason": str(exc)}


def _public(row):
    d = row["data"]
    return {
        "id": row["id"],
        "status": row["state"],
        "created_at": row["timestamp"],
        **{
            k: d[k]
            for k in (
                "input",
                "model",
                "max_cost_usd",
                "expires_at",
                "asset_id",
                "message",
            )
            if k in d
        },
    }


@router.get(base)
def list_jobs(pid: str):
    db = store()
    with db.engine.connect() as c:
        db.project(pid, c)
        rows = c.execute(
            select(records)
            .where(records.c.project_id == pid, records.c.kind == KIND)
            .order_by(records.c.timestamp.desc())
        ).mappings()
        return [_public(row) for row in rows]


@router.post(base + "/quote", status_code=201)
def quote(pid: str, body: QuoteRequest):
    model, rate, _ = _config()
    db = store()
    rid = str(body.request_id)
    item = body.model_dump(mode="json", exclude={"request_id"})
    with db.transaction() as c:
        doc = db.project(pid, c, lock=True)
        prior = c.execute(select(records).where(records.c.id == rid)).mappings().first()
        if prior:
            if (
                prior["project_id"] != pid
                or prior["kind"] != KIND
                or prior["data"]["input"] != item
            ):
                raise Conflict("The motion request ID belongs to another request.")
            return _public(prior)
        if doc["version"] != body.version:
            raise Conflict("Reload this project before quoting the shot.")
        if (
            not doc["brief"].strip()
            or not doc["script"].strip()
            or not any(
                s["id"] == body.shot_id and s["description"].strip()
                for s in doc["shots"]
            )
        ):
            raise ValueError(
                "Complete the brief, screenplay and selected shot direction before quoting motion."
            )
        cap = (rate * body.duration).quantize(
            Decimal("0.000001"), rounding=ROUND_CEILING
        )
        expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
        db.add_record(
            c,
            pid,
            KIND,
            "quoted",
            {
                "input": item,
                "model": model,
                "rate": str(rate),
                "max_cost_usd": float(cap),
                "expires_at": expires,
            },
            rid,
        )
        return _public(db.lookup(c, pid, rid, KIND))


def _mark(c, row, status, **changes):
    data = {**row["data"], **changes}
    c.execute(
        update(records).where(records.c.id == row["id"]).values(state=status, data=data)
    )


def _client():
    return httpx.Client(
        follow_redirects=False, timeout=httpx.Timeout(30, connect=8), trust_env=False
    )


def _json_request(method, url, key, payload=None):
    try:
        with (
            _client() as client,
            client.stream(
                method,
                url,
                headers={"Authorization": "Bearer " + key},
                **({"json": payload} if payload is not None else {}),
            ) as response,
        ):
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes():
                if len(raw) + len(chunk) > 256 * 1024:
                    raise ValueError("Oversize response")
                raw.extend(chunk)
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise ValueError("Invalid response")
        return body
    except (ValueError, httpx.HTTPError):
        raise ValueError("Could not confirm the xAI motion response.") from None


@router.post(base + "/{request_id}/submit")
def submit(pid: str, request_id: UUID, body: Authorization):
    db = store()
    rid = str(request_id)
    with db.transaction() as c:
        doc = db.project(pid, c, lock=True)
        row = db.lookup(c, pid, rid, KIND, lock=True)
        if row["state"] != "quoted":
            return _public(row)
        data, item = row["data"], row["data"]["input"]
        model, rate, key = _config()
        if (
            doc["version"] != item["version"]
            or model != data["model"]
            or rate != Decimal(data["rate"])
            or datetime.now(timezone.utc) >= datetime.fromisoformat(data["expires_at"])
        ):
            raise Conflict(
                "This quote expired or its inputs changed. Request a new quote."
            )
        cap = Decimal(str(data["max_cost_usd"]))
        if Decimal(str(body.authorized_cost_usd)) != cap:
            raise ValueError(
                "Authorize the exact quoted maximum before submitting the take."
            )
        used = c.execute(
            select(func.coalesce(func.sum(spend.c.amount), 0)).where(
                spend.c.project_id == pid
            )
        ).scalar_one()
        if Decimal(str(used)) + cap > Decimal(str(doc["budget_usd"])) + Decimal(
            "0.000000001"
        ):
            raise ValueError("Project budget would be exceeded.")
        c.execute(
            insert(spend).values(
                id=rid, project_id=pid, amount=float(cap), state="reserved"
            )
        )
        _mark(
            c,
            row,
            "submitting",
            message="Submission is recorded. If receipt remains unknown, contact the provider before any new submission.",
        )
    # Crossing this point can incur a charge. A crash, timeout or ambiguous response must never replay the POST.
    try:
        answer = _json_request(
            "POST",
            BASE_URL + "/generations",
            key,
            {
                "model": model,
                "prompt": item["prompt"],
                "duration": item["duration"],
                "aspect_ratio": item["aspect"],
                "resolution": "720p",
            },
        )
        remote_id = answer.get("request_id")
        if not isinstance(remote_id, str) or not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,160}", remote_id
        ):
            raise ValueError("Unconfirmed receipt")
    except ValueError:
        with db.transaction() as c:
            row = db.lookup(c, pid, rid, KIND, lock=True)
            _mark(
                c,
                row,
                "unconfirmed",
                message="The provider receipt is unknown. Re-submission is disabled for this request.",
            )
            c.execute(
                update(spend).where(spend.c.id == rid).values(state="unconfirmed")
            )
            return _public(db.lookup(c, pid, rid, KIND))
    with db.transaction() as c:
        row = db.lookup(c, pid, rid, KIND, lock=True)
        _mark(
            c,
            row,
            "pending",
            remote_id=remote_id,
            message="The provider is generating this take.",
        )
        return _public(db.lookup(c, pid, rid, KIND))


def _download(url, target):
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname != "vidgen.x.ai"
            or parts.port not in (None, 443)
            or parts.username
            or parts.password
            or parts.fragment
            or not parts.path.lower().endswith(".mp4")
        ):
            raise ValueError("Invalid generated media address")
        with _client() as client, client.stream("GET", url) as response:
            response.raise_for_status()
            if (
                response.is_redirect
                or int(response.headers.get("content-length", 0)) > MAX_MEDIA
            ):
                raise ValueError("Invalid generated file size")
            count = 0
            with target.open("wb") as file:
                for chunk in response.iter_bytes(1024 * 64):
                    count += len(chunk)
                    if count > MAX_MEDIA:
                        raise ValueError("Oversize generated media")
                    file.write(chunk)
        if not count:
            raise ValueError("Empty generated media")
        return validate_file(target, "video/mp4")
    except (ValueError, TypeError, httpx.HTTPError, OSError):
        raise ValueError(
            "The generated media could not be safely downloaded and verified."
        ) from None


def collect_motion(pid, rid):
    """Poll an existing request and import its candidate once. This function never submits."""
    db = store()
    with db.engine.connect() as c:
        row = db.lookup(c, pid, rid, KIND)
        if row["state"] != "pending":
            return _public(row)
        data = row["data"]
    # A changed model price doesn't change an existing receipt. The operator's disable switch still applies.
    if os.getenv("STUDIO_XAI_MOTION_ENABLED") != "1" or not _enabled(ROUTES["xai"]):
        raise ValueError("Enable the motion route before collecting this take.")
    answer = _json_request(
        "GET", BASE_URL + "/" + data["remote_id"], _secret(ROUTES["xai"])
    )
    status, video = answer.get("status"), answer.get("video") or {}
    if status in {"pending", "in_progress", "processing", "queued"}:
        return _public(row)
    if (
        status == "done"
        and isinstance(video, dict)
        and video.get("respect_moderation") is True
    ):
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "candidate.mp4"
            duration = _download(video.get("url", ""), file)
            digest, size = db.blob(file), file.stat().st_size
        with db.transaction() as c:
            doc = db.project(pid, c, lock=True)
            latest = db.lookup(c, pid, rid, KIND, lock=True)
            if latest["state"] != "pending":
                return _public(latest)
            aid = identifier()
            doc["assets"].append(
                {
                    "id": aid,
                    "name": "xai-take-" + rid[:8] + ".mp4",
                    "kind": "video",
                    "rights": "Unreviewed",
                    "source": "hosted-generation",
                    "media_type": "video/mp4",
                    "size": size,
                    "duration_seconds": duration,
                    "url": f"/api/projects/{pid}/assets/{aid}",
                    "sha256": digest,
                    "expiry": None,
                    "provenance": {
                        "request_id": rid,
                        "shot": data["input"]["shot_id"],
                        "version": data["input"]["version"],
                        "generation": {
                            "provider": "xai",
                            "model": data["model"],
                            "revision": data["model"],
                            "endpoint": "videos/generations",
                            "immutable_revision": False,
                        },
                    },
                }
            )
            db.save(c, doc, "Imported hosted motion candidate", doc["version"])
            _mark(
                c,
                latest,
                "completed",
                asset_id=aid,
                message="Candidate imported with rights awaiting review.",
            )
            c.execute(update(spend).where(spend.c.id == rid).values(state="estimated"))
            return _public(db.lookup(c, pid, rid, KIND))
    if status in {"failed", "expired", "done"}:
        with db.transaction() as c:
            latest = db.lookup(c, pid, rid, KIND, lock=True)
            if latest["state"] == "pending":
                _mark(
                    c,
                    latest,
                    "failed",
                    message="The provider produced no releasable video. Billing awaits reconciliation.",
                )
                c.execute(
                    update(spend).where(spend.c.id == rid).values(state="unconfirmed")
                )
            return _public(db.lookup(c, pid, rid, KIND))
    raise ValueError(
        "Unrecognized provider status. The submission will not be replayed."
    )


@router.post(base + "/{request_id}/collect")
def collect(pid: str, request_id: UUID):
    return collect_motion(pid, str(request_id))
