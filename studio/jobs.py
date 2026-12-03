"""Durable local jobs. PostgreSQL and Temporal can run workers on separate machines."""

import mimetypes
import tempfile
import threading
import time
from pathlib import Path

from sqlalchemy import select, update

from .conformance import recipient_settings, write_report
from .domain import check_voice_consent, cleared_snapshot, identifier, quality
from .registry import generation_checks
from .storage import materialize, records, revisions, store

JOB_KINDS = ("render", "generation", "repair-loop")


def mark(conn, row, state, data):
    conn.execute(
        update(records).where(records.c.id == row["id"]).values(state=state, data=data)
    )


def public_job(row):
    data = row["data"]
    return {
        "id": row["id"],
        "status": row["state"],
        "kind": row["kind"],
        "version": data["version"],
        **data["params"],
        "files": {
            k: f"/api/projects/{row['project_id']}/jobs/{row['id']}/files/{k}"
            for k in data.get("outputs", {})
        },
        "result": data.get("result"),
        "error": data.get("error"),
        **(
            {
                "can_retry_review": bool(
                    row["state"] == "failed"
                    and (data.get("loop", {}).get("pending") or {}).get("video")
                )
            }
            if row["kind"] == "repair-loop"
            else {}
        ),
        "created_at": row["timestamp"],
    }


def enqueue(conn, project, kind, params):
    rid = store().add_record(
        conn,
        project["id"],
        kind,
        "queued",
        dict(version=project["version"], params=params),
    )
    return public_job(store().lookup(conn, project["id"], rid))


def next_jobs():
    with store().engine.connect() as c:
        rows = c.execute(
            select(records.c.id, records.c.project_id, records.c.state, records.c.data)
            .where(
                records.c.kind.in_(JOB_KINDS),
                records.c.state.in_(["queued", "running"]),
            )
            .order_by(records.c.timestamp)
        ).mappings()
        return [
            (r["project_id"], r["id"])
            for r in rows
            if r["state"] == "queued" or r["data"].get("lease", 0) < time.time()
        ][:8]


def run_one(pid, rid):
    db = store()
    token = identifier()
    with db.transaction() as c:
        row = db.lookup(c, pid, rid, lock=True)
        if row["state"] != "queued" and (
            row["state"] != "running" or row["data"].get("lease", 0) > time.time()
        ):
            return
        data = row["data"]
        data.update(lease=time.time() + 120, owner=token)
        mark(c, row, "running", data)
        kind = row["kind"]
        doc = c.execute(
            select(revisions.c.doc).where(
                revisions.c.project_id == pid, revisions.c.version == data["version"]
            )
        ).scalar_one()
    stop = threading.Event()

    def heartbeat():
        while not stop.wait(25):
            with db.transaction() as c:
                row = db.lookup(c, pid, rid, lock=True)
                if row["state"] != "running" or row["data"].get("owner") != token:
                    return
                mark(c, row, "running", dict(row["data"], lease=time.time() + 120))

    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    outputs = {}
    try:
        params = data["params"]
        asset = None
        with (
            tempfile.TemporaryDirectory(prefix="studio-output-") as tmp,
            materialize(doc) as paths,
        ):
            out = Path(tmp)
            if kind == "repair-loop":
                from .repair_loop import run_repair_loop

                run_repair_loop(db, pid, rid, token, doc, paths, out)
                return
            if kind == "render":
                from .media import render_project

                profile = dict(params.get("settings") or {}, name=params["profile"])
                if params["profile"] == "clean":
                    profile["clean"] = True
                if params["profile"] == "tv-review" and params["mode"] == "master":
                    profile.setdefault("codec", "prores")
                profile.update(
                    recipient_settings(doc, params["aspect"], params["mode"])
                )
                if params["mode"] == "master":
                    current = db.project(pid)
                    doc = cleared_snapshot(doc, current, params["aspect"])
                    if not quality(doc, params["language"], params["aspect"])["ready"]:
                        raise ValueError(
                            "Clearance or production requirements changed before mastering"
                        )
                review = doc.get("ad_review") or {}
                if doc["format"] == "ad" and review.get("realistic_digital_character"):
                    notice = review.get("disclosure", {}).get(params["language"], "")
                    if notice:
                        for shot in doc["shots"]:
                            overlays = shot.setdefault("overlay", {})
                            overlays[params["language"]] = "\n".join(
                                filter(None, [overlays.get(params["language"]), notice])
                            )
                result = render_project(
                    doc,
                    paths,
                    out,
                    params["language"],
                    params["aspect"],
                    params["mode"],
                    profile,
                )
                report = write_report(
                    doc,
                    out,
                    result,
                    params["language"],
                    params["aspect"],
                    params["mode"],
                )
                result["qc_report"] = report["filename"]
                if params["mode"] == "master" and report["status"] == "failed":
                    report_path = out / report["filename"]
                    outputs["qc_report"] = dict(
                        sha256=db.blob(report_path), name=report_path.name
                    )
                    raise ValueError(
                        "Recipient profile failed: " + ", ".join(report["failures"])
                    )
                for label, name in result.items():
                    if isinstance(name, str) and len(name) < 240:
                        file = (out / name).resolve()
                        if file.is_relative_to(out.resolve()) and file.is_file():
                            outputs[label] = dict(sha256=db.blob(file), name=file.name)
                if "video" not in outputs:
                    raise ValueError("Renderer returned no video")
                result = {"files": list(outputs), "conformance": report["status"]}
            else:
                from .workers.inference import generate_local

                shot = next(s for s in doc["shots"] if s["id"] == params["shot_id"])
                typ = params["kind"]
                ext = {"image": "png", "video": "mp4", "voice": "wav"}[typ]
                filename = f"{typ}-{rid[:8]}.{ext}"
                file = out / filename
                prompt = params.get("prompt") or (
                    shot["voiceover"].get(params["language"], "")
                    if typ == "voice"
                    else shot["description"]
                )
                ref = params.get("reference_id") or (
                    shot.get("keyframe_id") if typ == "video" else None
                )
                if typ == "voice" and ref:
                    check_voice_consent(db.project(pid), ref)
                ingredients = params.get("ingredients", {})
                prompt = ingredients.get("prompt", prompt)
                refs = ingredients.get("references", [ref] if ref else [])
                ref = refs[0] if refs else None
                reference_path = paths.get(ref)
                end_ref = params.get("end_reference_id")
                if typ == "image" and len(refs) > 1:
                    from .ingredients import contact_sheet

                    reference_path = out / "reference-sheet.png"
                    contact_sheet([paths[aid] for aid in refs]).save(reference_path)
                result = generate_local(
                    typ,
                    prompt,
                    file,
                    reference=reference_path,
                    end_reference=paths[end_ref] if end_ref else None,
                    language=params["language"],
                    aspect=params["aspect"],
                    duration=shot["duration"],
                    seed=params["seed"],
                )
                if params.get("region"):
                    from .regions import composite_region

                    composite_region(file, paths[ref], params["region"])
                    import hashlib

                    with file.open("rb") as src:
                        result = dict(
                            result,
                            region=params["region"],
                            reference=ref,
                            sha256=hashlib.file_digest(src, "sha256").hexdigest(),
                        )
                asset_id = identifier()
                asset = dict(
                    id=asset_id,
                    name=filename,
                    kind=typ,
                    rights="Unreviewed",
                    media_type=mimetypes.guess_type(filename)[0],
                    url=f"/api/projects/{pid}/assets/{asset_id}",
                    sha256=db.blob(file),
                    source="local-generation",
                    provenance=dict(
                        job=rid,
                        inputs=refs,
                        prompt=prompt,
                        shot=shot["id"],
                        version=doc["version"],
                        generation=result,
                        **(
                            {"frame_anchors": {"start": ref, "end": end_ref}}
                            if end_ref
                            else {}
                        ),
                    ),
                    expiry=None,
                )
                result = {"asset_id": asset_id, "generation": result}
        with db.transaction() as c:
            row = db.lookup(c, pid, rid, lock=True)
            if row["state"] != "running" or row["data"].get("owner") != token:
                return
            if kind == "render" and params["mode"] == "master":
                current = db.project(pid, c, lock=True)
                if not quality(
                    cleared_snapshot(doc, current, params["aspect"]),
                    params["language"],
                    params["aspect"],
                )["ready"] or generation_checks(doc, c, aspect=params["aspect"]):
                    raise ValueError("Clearance changed during mastering")
            if asset:
                current = db.project(pid, c, lock=True)
                if params["kind"] == "voice" and ref:
                    check_voice_consent(current, ref)
                current["assets"].append(asset)
                db.save(c, current, "Generated shot candidate", current["version"])
            mark(c, row, "completed", dict(row["data"], outputs=outputs, result=result))
    except Exception as exc:
        with db.transaction() as c:
            row = db.lookup(c, pid, rid, lock=True)
            if row["state"] == "running" and row["data"].get("owner") == token:
                mark(
                    c,
                    row,
                    "failed",
                    dict(
                        row["data"],
                        outputs=row["data"].get("outputs", {})
                        if kind == "repair-loop"
                        else {k: v for k, v in outputs.items() if k == "qc_report"},
                        error=str(exc)[:900] or type(exc).__name__,
                    ),
                )
    finally:
        stop.set()
        thread.join(timeout=3)


class LocalWorker:
    def __init__(self):
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(
            target=self.loop, daemon=True, name="studio-jobs"
        )

    def loop(self):
        while not self.stop.is_set():
            try:
                pending = next_jobs()
                if pending:
                    run_one(*pending[0])
                    continue
            except Exception as exc:
                self.error = type(exc).__name__
            self.stop.wait(0.5)


if __name__ == "__main__":
    LocalWorker().loop()
