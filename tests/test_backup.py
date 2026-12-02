from zipfile import ZipFile

import pytest
from sqlalchemy import select

from studio.backup import create, restore
from studio.domain import NewProject, identifier, project_document
from studio.storage import Store, records, revisions


def test_complete_recovery_includes_history_cuts_and_original_media(tmp_path):
    live = Store(tmp_path / "live")
    source = tmp_path / "art.bin"
    source.write_bytes(b"frozen asset data")
    digest = live.blob(source)
    with live.transaction() as c:
        doc = live.save(
            c,
            project_document(
                NewProject(title="Recovery", duration=20, template="product")
            ),
            "New",
        )
        aid = identifier()
        doc["assets"].append(dict(id=aid, name="art.bin", sha256=digest))
        live.save(c, doc, "Media imported", 1)
        live.add_record(
            c, doc["id"], "cut", "saved", {"version": 1, "label": "First cut"}
        )
        live.add_record(c, doc["id"], "review", "open", {"version": 2})
    out = tmp_path / "production.zip"
    counts = create(live, out)
    assert counts["revisions"] == 2
    other = Store(tmp_path / "recovered")
    assert restore(other, out) == 1
    assert other.resolve(digest).read_bytes() == source.read_bytes()
    assert other.project(doc["id"])["version"] == 2
    with other.engine.connect() as c:
        assert c.execute(
            select(revisions.c.version).order_by(revisions.c.version)
        ).scalars().all() == [1, 2]
        assert (
            c.execute(
                select(records.c.state).where(records.c.kind == "review")
            ).scalar_one()
            == "revoked"
        )
        assert (
            c.execute(
                select(records.c.data).where(records.c.kind == "cut")
            ).scalar_one()["version"]
            == 1
        )
    with pytest.raises(ValueError, match="empty"):
        restore(other, out)
    broken = tmp_path / "broken.zip"
    with ZipFile(out) as src, ZipFile(broken, "w") as dst:
        for name in src.namelist():
            dst.writestr(
                name, b"corrupt" if name.startswith("blobs/") else src.read(name)
            )
    empty = Store(tmp_path / "empty")
    with pytest.raises(ValueError, match="checksum"):
        restore(empty, broken)
    with pytest.raises(KeyError):
        empty.project(doc["id"])
