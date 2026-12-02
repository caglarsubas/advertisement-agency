"""Local authoring storage with PostgreSQL and S3 deployment options."""

import hashlib
import os
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from sqlalchemy import (
    JSON,
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    event,
    insert,
    select,
    update,
)

from .domain import identifier


class Conflict(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


schema = MetaData()
projects = Table(
    "projects",
    schema,
    Column("id", String, primary_key=True),
    Column("version", Integer, nullable=False),
    Column("doc", JSON, nullable=False),
)
revisions = Table(
    "revisions",
    schema,
    Column("project_id", String, primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("timestamp", String),
    Column("reason", String),
    Column("doc", JSON),
)
records = Table(
    "records",
    schema,
    Column("id", String, primary_key=True),
    Column("project_id", String, nullable=False, index=True),
    Column("kind", String, nullable=False),
    Column("state", String, index=True),
    Column("timestamp", String),
    Column("data", JSON, nullable=False),
)
spend = Table(
    "spend",
    schema,
    Column("id", String, primary_key=True),
    Column("project_id", String, index=True),
    Column("amount", Float, nullable=False),
    Column("state", String, nullable=False),
)


class Store:
    def __init__(self, root, url=None, bucket=None):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            url or f"sqlite:///{self.root / 'studio.db'}", pool_pre_ping=True
        )
        if self.engine.dialect.name == "sqlite":

            @event.listens_for(self.engine, "connect")
            def sqlite_settings(conn, _):
                conn.execute("PRAGMA busy_timeout=20000")
                conn.execute("PRAGMA journal_mode=WAL")

        schema.create_all(self.engine)
        self.bucket = bucket
        if bucket:
            import boto3

            self.s3 = boto3.client("s3", endpoint_url=os.getenv("STUDIO_S3_ENDPOINT"))

    @contextmanager
    def transaction(self):
        with self.engine.connect() as c:
            if self.engine.dialect.name == "sqlite":
                c.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                c.begin()
            try:
                yield c
                c.commit()
            except BaseException:
                c.rollback()
                raise

    def project(self, pid, conn=None, lock=False):
        if conn is None:
            with self.engine.connect() as c:
                return self.project(pid, c)
        query = select(projects.c.doc).where(projects.c.id == pid)
        doc = conn.execute(
            query.with_for_update() if lock else query
        ).scalar_one_or_none()
        if doc is None:
            raise KeyError("Project not found")
        return doc

    def save(self, c, doc, reason, old_version=None):
        ver = (old_version or 0) + 1
        doc["version"] = ver
        pid = doc["id"]
        if old_version is None:
            c.execute(insert(projects).values(id=pid, version=ver, doc=doc))
        elif (
            c.execute(
                update(projects)
                .where(projects.c.id == pid, projects.c.version == old_version)
                .values(doc=doc, version=ver)
            ).rowcount
            != 1
        ):
            raise Conflict("Project changed. Reload and try again.")
        c.execute(
            insert(revisions).values(
                project_id=pid, version=ver, doc=doc, reason=reason, timestamp=now()
            )
        )
        return doc

    def add_record(self, c, pid, kind, state, data, rid=None):
        rid = rid or identifier()
        c.execute(
            insert(records).values(
                id=rid,
                project_id=pid,
                kind=kind,
                state=state,
                timestamp=now(),
                data=data,
            )
        )
        return rid

    def lookup(self, c, pid, rid, kind=None, lock=False):
        query = select(records).where(records.c.project_id == pid, records.c.id == rid)
        if kind:
            query = query.where(records.c.kind == kind)
        row = c.execute(query.with_for_update() if lock else query).mappings().first()
        if not row:
            raise KeyError("Record not found")
        return row

    def blob(self, path):
        h = hashlib.sha256()
        with Path(path).open("rb") as f:
            for buf in iter(lambda: f.read(1024 * 1024), b""):
                h.update(buf)
        digest = h.hexdigest()
        target = self.root / "blobs" / digest[:2] / digest
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            with (
                tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp,
                Path(path).open("rb") as src,
            ):
                shutil.copyfileobj(src, tmp)
            os.replace(tmp.name, target)
        if self.bucket:
            self.s3.upload_file(str(target), self.bucket, f"blobs/{digest}")
        return digest

    def resolve(self, digest):
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("Invalid asset fingerprint")
        path = self.root / "blobs" / digest[:2] / digest
        if not path.exists() and self.bucket:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                tmp_name = tmp.name
            try:
                self.s3.download_file(self.bucket, f"blobs/{digest}", tmp_name)
                with open(tmp_name, "rb") as downloaded:
                    if hashlib.file_digest(downloaded, "sha256").hexdigest() != digest:
                        raise IOError("Stored object failed its content hash")
                os.replace(tmp_name, path)
            finally:
                Path(tmp_name).unlink(missing_ok=True)
        if not path.is_file():
            raise FileNotFoundError("Stored media unavailable")
        return path


_instance = None
_lock = Lock()


def store():
    global _instance
    with _lock:
        if _instance is None:
            _instance = Store(
                os.getenv("STUDIO_DATA_DIR", "data"),
                os.getenv("STUDIO_DATABASE_URL"),
                os.getenv("STUDIO_S3_BUCKET"),
            )
        return _instance


@contextmanager
def materialize(doc):
    """Give libraries paths with their original safe media extension."""
    with tempfile.TemporaryDirectory(prefix="studio-input-") as directory:
        paths = {}
        for index, a in enumerate(doc["assets"]):
            src = store().resolve(a["sha256"])
            target = Path(directory) / (
                str(index) + Path(a["name"]).suffix.lower()[:12]
            )
            try:
                os.link(src, target)
            except OSError:
                shutil.copyfile(src, target)
            paths[a["id"]] = target
        yield paths
