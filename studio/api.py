import hashlib
import hmac
import ipaddress
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, ValidationError
from sqlalchemy import select

from .domain import (
    ASPECT,
    LANG,
    Document,
    Model,
    NewProject,
    apply_changes,
    ensure_locked_units,
    project_document,
    quality,
)
from .jobs import LocalWorker, public_job
from .storage import Conflict, now, projects, records, revisions, store

ROOT = Path(__file__).resolve().parent.parent


@asynccontextmanager
async def lifespan(app):
    store()
    worker = (
        LocalWorker() if os.getenv("STUDIO_WORKER", "embedded") == "embedded" else None
    )
    if worker:
        worker.thread.start()
    yield
    if worker:
        worker.stop.set()
        worker.thread.join(timeout=2)


app = FastAPI(title="Advertisement Agency Studio", version="0.1.0", lifespan=lifespan)


def cookie_value(token):
    return hmac.new(token.encode(), b"studio-browser-v1", hashlib.sha256).hexdigest()


@app.middleware("http")
async def staff_access(request, call_next):
    origin = request.headers.get("origin")
    if (
        request.method not in {"GET", "HEAD", "OPTIONS"}
        and origin
        and urlsplit(origin).netloc != request.headers.get("host")
    ):
        return JSONResponse({"detail": "Cross-origin changes are disabled"}, 403)
    path = request.url.path
    if path not in {"/login", "/api/health"} and not path.startswith("/review/"):
        token = os.getenv("STUDIO_ACCESS_TOKEN")
        if token:
            auth = request.headers.get("authorization", "")
            cookies = request.cookies.get("studio_session", "")
            if not (
                secrets.compare_digest(auth.encode(), f"Bearer {token}".encode())
                or secrets.compare_digest(
                    cookies.encode(), cookie_value(token).encode()
                )
            ):
                return (
                    JSONResponse({"detail": "Studio sign-in required"}, 401)
                    if path.startswith("/api")
                    else RedirectResponse("/login", 303)
                )
        else:
            remote = request.client.host if request.client else ""
            try:
                local = ipaddress.ip_address(remote).is_loopback
            except ValueError:
                local = remote in {"localhost", "testclient"}
            host = request.url.hostname or ""
            if host not in {"localhost", "127.0.0.1", "::1", "testserver"}:
                return JSONResponse(
                    {
                        "detail": "Use the studio loopback address or configure authenticated hosting"
                    },
                    403,
                )
            if not local:
                return JSONResponse(
                    {"detail": "Set STUDIO_ACCESS_TOKEN for network hosting"}, 403
                )
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login():
    return '<main><h1>Studio sign-in</h1><form method="post"><label>Studio access token <input name="token" type="password" required></label> <button>Sign in</button></form></main>'


@app.post("/login", include_in_schema=False)
def sign_in(request: Request, token: str = Form(...)):
    configured = os.getenv("STUDIO_ACCESS_TOKEN")
    if not configured or not secrets.compare_digest(
        token.encode(), configured.encode()
    ):
        raise HTTPException(403, "Invalid access token")
    response = RedirectResponse("/", 303)
    response.set_cookie(
        "studio_session",
        cookie_value(token),
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        max_age=28800,
    )
    return response


@app.exception_handler(Conflict)
async def conflict_handler(request, exc):
    return JSONResponse({"detail": str(exc)}, 409)


@app.exception_handler(KeyError)
async def missing_handler(request, exc):
    return JSONResponse({"detail": str(exc.args[0])}, 404)


@app.exception_handler(ValueError)
async def invalid_handler(request, exc):
    if isinstance(exc, ValidationError):
        msg = "; ".join(
            ".".join(str(v) for v in err["loc"]) + " " + err["msg"]
            for err in exc.errors()
        )[:800]
    else:
        msg = str(exc)[:800]
    return JSONResponse({"detail": msg}, 422)


@app.get("/api/health")
def health():
    return {"status": "ok"}


class Patch(Model):
    version: int = Field(ge=1)
    changes: dict


class Version(Model):
    version: int = Field(ge=1)


@app.post("/api/projects", status_code=201)
def create_project(spec: NewProject):
    doc = project_document(spec)
    with store().transaction() as c:
        return store().save(c, doc, "Created project")


@app.get("/api/projects")
def list_projects():
    with store().engine.connect() as c:
        return [
            {
                k: d[k]
                for k in ("id", "title", "format", "duration", "version", "languages")
            }
            for d in c.execute(select(projects.c.doc)).scalars()
        ]


@app.get("/api/projects/{pid}")
def project(pid: str):
    with store().engine.connect() as c:
        doc = store().project(pid, c)
        jobs = c.execute(
            select(records)
            .where(records.c.project_id == pid, records.c.kind == "render")
            .order_by(records.c.timestamp.desc())
        ).mappings()
        return dict(doc, deliverables=[public_job(r) for r in jobs])


@app.patch("/api/projects/{pid}")
def patch(pid: str, body: Patch):
    with store().transaction() as c:
        doc = store().project(pid, c, lock=True)
        if doc["version"] != body.version:
            raise Conflict("Project changed. Reload before saving.")
        return store().save(
            c,
            apply_changes(doc, body.changes),
            "Edited " + ", ".join(body.changes),
            body.version,
        )


@app.get("/api/projects/{pid}/qc")
def qc(pid: str, language: LANG | None = None, aspect: ASPECT | None = None):
    with store().engine.connect() as c:
        doc = store().project(pid, c)
        result = quality(doc, language, aspect)
        issues = registry.generation_checks(doc, c, aspect=aspect)
        result["checks"].append(
            dict(
                id="model_rights",
                label="Model revision rights",
                ok=not issues,
                detail="; ".join(issues) or "Model rights checks passed.",
            )
        )
        result["ready"] = result["ready"] and not issues
        return result


@app.get("/api/projects/{pid}/revisions")
def history(pid: str):
    with store().engine.connect() as c:
        store().project(pid, c)
        return [
            dict(r)
            for r in c.execute(
                select(revisions.c.version, revisions.c.reason, revisions.c.timestamp)
                .where(revisions.c.project_id == pid)
                .order_by(revisions.c.version.desc())
            ).mappings()
        ]


@app.post("/api/projects/{pid}/revisions/{v}/restore")
def restore(pid: str, v: int, body: Version):
    with store().transaction() as c:
        current = store().project(pid, c, lock=True)
        if current["version"] != body.version:
            raise Conflict("Project changed before restore")
        old = c.execute(
            select(revisions.c.doc).where(
                revisions.c.project_id == pid, revisions.c.version == v
            )
        ).scalar_one_or_none()
        if old is None:
            raise KeyError("Revision not found")
        # Media and current permissions remain in the asset library across creative restores.
        ensure_locked_units(current, old)
        old.update(
            assets=current["assets"], approvals=[], budget_usd=current["budget_usd"]
        )
        return store().save(
            c,
            Document.model_validate(old).model_dump(),
            f"Restored revision {v}",
            body.version,
        )


class Approval(Model):
    aspect: ASPECT | None = None
    stage: str = Field(pattern="^(script|boards|final)$")
    reviewer: str = Field(min_length=1, max_length=160, pattern=r"\S")
    notes: str = Field(default="", max_length=10000)
    version: int | None = None


@app.post("/api/projects/{pid}/approvals")
def approval(pid: str, body: Approval):
    with store().transaction() as c:
        doc = store().project(pid, c, lock=True)
        if body.version and body.version != doc["version"]:
            raise Conflict("Production has changed since review")
        if body.aspect and body.stage != "final":
            raise ValueError("Only final sign-off can be scoped to a frame")
        flags = {q["id"]: q["ok"] for q in quality(doc, aspect=body.aspect)["checks"]}
        stages = {a["stage"] for a in doc["approvals"]}
        if body.stage == "script" and not (flags["script"] and flags["brief"]):
            raise ValueError("Add the brief and script before approval")
        if body.stage == "boards" and not (
            "script" in stages and flags["boards"] and flags["duration"]
        ):
            raise ValueError(
                "Approve the script and all timed shots before approving boards"
            )
        if body.stage == "final" and not (
            "boards" in stages
            and flags["rights"]
            and flags["clearance"]
            and flags["visuals"]
        ):
            raise ValueError(
                "Approve boards and clear selected media and rights before final sign-off"
            )
        doc["approvals"] = [
            a
            for a in doc["approvals"]
            if a["stage"] != body.stage
            or (body.aspect and a.get("aspect") != body.aspect)
        ]
        doc["approvals"].append(
            dict(
                **body.model_dump(exclude={"version"}),
                version=doc["version"],
                timestamp=now(),
            )
        )
        return store().save(c, doc, "Approved " + body.stage, doc["version"])


from . import (
    archive,
    assets,
    assistant,
    conform,
    connection_settings,
    delivery,
    metrics,
    planning,
    premium,
    registry,
    series,
)

app.include_router(connection_settings.router)
app.include_router(conform.router)
app.include_router(premium.router)
app.include_router(registry.router)
app.include_router(planning.router)
app.include_router(metrics.router)
app.include_router(series.router)
app.include_router(archive.router)
app.include_router(assets.router)
app.include_router(assistant.router)
app.include_router(delivery.router)
if (ROOT / "frontend/dist/index.html").exists():
    app.mount(
        "/", StaticFiles(directory=ROOT / "frontend/dist", html=True), name="studio"
    )
else:

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def building():
        return '<main><h1>Advertisement Agency Studio</h1><p>Build the studio with <code>npm --prefix frontend run build</code> and restart the server.</p><a href="/docs">Production API</a></main>'
