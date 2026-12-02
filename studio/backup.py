"""Create and restore a complete studio data backup. Run on the studio host."""

import argparse
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from sqlalchemy import func, insert, select

from .storage import Store, projects, records, revisions, spend, store

TABLES = (projects, revisions, records, spend)


def media_refs(table, row):
    if table.name in {"projects", "revisions"}:
        return {a["sha256"] for a in row["doc"]["assets"]}
    if table.name == "records" and row["kind"] in {"render", "generation"}:
        return {out["sha256"] for out in row["data"].get("outputs", {}).values()}
    return set()


def create(db: Store, destination: Path):
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError("Choose a new backup filename")
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        tmp = Path(work) / "backup.zip"
        blob_ids = set()
        index = {"format": "studio-recovery-v1", "tables": {}}
        with db.engine.connect() as c, ZipFile(tmp, "w", allowZip64=True) as z:
            if db.engine.dialect.name == "postgresql":
                c = c.execution_options(isolation_level="REPEATABLE READ")
            else:
                c.exec_driver_sql("BEGIN")
            for table in TABLES:
                name = f"database/{table.name}.jsonl"
                digest = hashlib.sha256()
                count = 0
                with z.open(name, "w", force_zip64=True) as out:
                    for item in c.execute(select(table)).mappings():
                        row = dict(item)
                        blob_ids.update(media_refs(table, row))
                        line = (
                            json.dumps(row, ensure_ascii=False, separators=(",", ":"))
                            + "\n"
                        ).encode()
                        digest.update(line)
                        out.write(line)
                        count += 1
                index["tables"][table.name] = {
                    "sha256": digest.hexdigest(),
                    "count": count,
                }
            for digest in sorted(blob_ids):
                z.write(db.resolve(digest), "blobs/" + digest, compress_type=ZIP_STORED)
            index["blobs"] = sorted(blob_ids)
            z.writestr("recovery.json", json.dumps(index), compress_type=ZIP_DEFLATED)
        os.chmod(tmp, 0o600)
        os.link(tmp, destination)
    return {name: row["count"] for name, row in index["tables"].items()}


def restore(db: Store, source: Path):
    with ZipFile(source) as z, db.transaction() as c:
        if any(
            c.execute(select(func.count()).select_from(t)).scalar_one() for t in TABLES
        ):
            raise ValueError("Restore requires a new, empty studio database")
        index = json.loads(z.read("recovery.json"))
        if index.get("format") != "studio-recovery-v1" or set(index["tables"]) != {
            t.name for t in TABLES
        }:
            raise ValueError("Invalid recovery archive version or table list")
        expected = set(index["blobs"])
        if any(
            len(k) != 64 or any(v not in "0123456789abcdef" for v in k)
            for k in expected
        ):
            raise ValueError("Invalid recovery object digest")
        allowed = (
            {"recovery.json"}
            | {"database/" + t.name + ".jsonl" for t in TABLES}
            | {"blobs/" + k for k in expected}
        )
        if set(z.namelist()) != allowed or len(z.infolist()) != len(allowed):
            raise ValueError("Invalid or duplicate archive members")
        used = set()
        for table in TABLES:
            with z.open("database/" + table.name + ".jsonl") as src:
                count = 0
                digest = hashlib.sha256()
                for line in src:
                    digest.update(line)
                    row = json.loads(line)
                    if set(row) != {col.name for col in table.columns}:
                        raise ValueError("Invalid database row")
                    used.update(media_refs(table, row))
                    if (
                        table.name == "records"
                        and row["kind"] == "review"
                        and row["state"] == "open"
                    ):
                        row["state"] = "revoked"
                    if (
                        table.name == "records"
                        and row["kind"] in {"render", "generation"}
                        and row["state"] == "running"
                    ):
                        row["state"] = "queued"
                        row["data"].pop("owner", None)
                        row["data"].pop("lease", None)
                    c.execute(insert(table).values(**row))
                    count += 1
                if index["tables"][table.name] != {
                    "count": count,
                    "sha256": digest.hexdigest(),
                }:
                    raise ValueError("Database checksum or count mismatch")
        if used != expected:
            raise ValueError("Missing or unreferenced recovery media")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "blob"
            for key in sorted(expected):
                with z.open("blobs/" + key) as src, path.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                if db.blob(path) != key:
                    raise ValueError("Recovery media checksum mismatch")
    return len(expected)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["create", "restore"])
    p.add_argument("archive", type=Path)
    args = p.parse_args()
    if args.action == "create":
        print("Saved tables", create(store(), args.archive))
    else:
        print("Restored database and media objects", restore(store(), args.archive))


if __name__ == "__main__":
    main()
