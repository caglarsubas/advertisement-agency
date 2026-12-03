import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from studio import premium, storage
from studio.domain import NewProject, project_document


@pytest.fixture
def setup(tmp_path, monkeypatch):
    db = storage.Store(tmp_path / "studio")
    monkeypatch.setattr(storage, "_instance", db)
    monkeypatch.setenv("STUDIO_XAI_MOTION_ENABLED", "1")
    monkeypatch.setenv("STUDIO_XAI_MOTION_PRICING", "grok-imagine-video-1.5-lite,0.12")
    monkeypatch.setenv("STUDIO_ASSISTANT_PROVIDERS", "xai")
    monkeypatch.setenv("XAI_API_KEY", "fixture-key")
    doc = project_document(NewProject(title="Fixture", template="product", duration=10))
    doc["budget_usd"] = 2
    with db.transaction() as c:
        db.save(c, doc, "Fixture")
    req = premium.QuoteRequest(
        request_id=uuid4(),
        version=1,
        shot_id=doc["shots"][0]["id"],
        prompt="A studio product shot",
        duration=5,
        aspect="9:16",
    )
    yield db, doc["id"], req
    db.engine.dispose()


def mock_transport(monkeypatch, respond):
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(
        premium,
        "_client",
        lambda: httpx.Client(transport=transport, follow_redirects=False),
    )


def test_quoted_motion_single_submission_and_collection(setup, monkeypatch, tmp_path):
    db, pid, req = setup
    file = tmp_path / "fixture.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=s=64x96:r=12:d=0.5",
            "-c:v",
            "libx264",
            str(file),
        ],
        check=True,
    )
    methods = []
    pending = [True]

    def respond(call):
        methods.append(call.method)
        if call.url.host == "vidgen.x.ai":
            assert "authorization" not in call.headers
            return httpx.Response(200, content=file.read_bytes())
        assert call.headers["authorization"] == "Bearer fixture-key"
        if call.method == "POST":
            assert str(call.url) == "https://api.x.ai/v1/videos/generations"
            assert json.loads(call.content)["aspect_ratio"] == "9:16"
            return httpx.Response(200, json={"request_id": "server-receipt"})
        if pending:
            pending.pop()
            return httpx.Response(200, json={"status": "pending"})
        return httpx.Response(
            200,
            json={
                "status": "done",
                "video": {
                    "url": "https://vidgen.x.ai/o/asset.mp4",
                    "respect_moderation": True,
                },
            },
        )

    mock_transport(monkeypatch, respond)
    q = premium.quote(pid, req)
    assert q["max_cost_usd"] == 0.6 and not methods
    auth = premium.Authorization(authorized_cost_usd=0.6)
    with ThreadPoolExecutor(2) as pool:
        states = [
            r["status"]
            for r in pool.map(
                lambda _: premium.submit(pid, req.request_id, auth), range(2)
            )
        ]
    assert "pending" in states and methods == ["POST"]
    assert premium.collect(pid, req.request_id)["status"] == "pending"
    result = premium.collect(pid, req.request_id)
    assert (
        result["status"] == "completed"
        and premium.collect(pid, req.request_id) == result
    )
    assert methods == ["POST", "GET", "GET", "GET"]
    doc = db.project(pid)
    assert len(doc["assets"]) == 1 and doc["assets"][0]["rights"] == "Unreviewed"
    assert doc["shots"][0]["asset_id"] is None
    assert doc["assets"][0]["provenance"]["generation"]["immutable_revision"] is False
    with db.engine.connect() as c:
        assert c.execute(
            select(storage.spend.c.state, storage.spend.c.amount)
        ).all() == [("estimated", 0.6)]


def test_disabled_repricing_budget_and_exact_authorization(setup, monkeypatch):
    db, pid, req = setup
    mock_transport(monkeypatch, lambda _: pytest.fail("Must not contact xAI"))
    monkeypatch.delenv("STUDIO_XAI_MOTION_ENABLED")
    assert premium.configuration()["configured"] is False
    with pytest.raises(ValueError, match="disabled"):
        premium.quote(pid, req)
    monkeypatch.setenv("STUDIO_XAI_MOTION_ENABLED", "1")
    premium.quote(pid, req)
    with pytest.raises(ValueError, match="exact"):
        premium.submit(
            pid, req.request_id, premium.Authorization(authorized_cost_usd=0.5)
        )
    monkeypatch.setenv("STUDIO_XAI_MOTION_PRICING", "grok-imagine-video-1.5-lite,0.13")
    with pytest.raises(storage.Conflict):
        premium.submit(
            pid, req.request_id, premium.Authorization(authorized_cost_usd=0.6)
        )
    monkeypatch.setenv("STUDIO_XAI_MOTION_PRICING", "grok-imagine-video-1.5-lite,2")
    dear = req.model_copy(update={"request_id": uuid4()})
    premium.quote(pid, dear)
    with pytest.raises(ValueError, match="budget"):
        premium.submit(
            pid, dear.request_id, premium.Authorization(authorized_cost_usd=10)
        )
    with db.engine.connect() as c:
        assert not c.execute(select(storage.spend)).first()


def test_ambiguous_paid_submission_never_replays(setup, monkeypatch):
    db, pid, req = setup
    calls = []

    def timeout(request):
        calls.append(request.method)
        raise httpx.ReadTimeout("uncertain", request=request)

    mock_transport(monkeypatch, timeout)
    premium.quote(pid, req)
    for _ in range(3):
        assert (
            premium.submit(
                pid, req.request_id, premium.Authorization(authorized_cost_usd=0.6)
            )["status"]
            == "unconfirmed"
        )
        assert premium.collect(pid, req.request_id)["status"] == "unconfirmed"
    assert calls == ["POST"]
    with db.engine.connect() as c:
        assert c.execute(select(storage.spend.c.state)).scalar_one() == "unconfirmed"


def test_collection_rejects_off_origin_moderation_and_redirects(setup, monkeypatch):
    db, pid, req = setup
    payload = {
        "status": "done",
        "video": {"url": "https://localhost/unsafe.mp4", "respect_moderation": True},
    }
    downloads = []

    def respond(call):
        if call.method == "POST":
            return httpx.Response(200, json={"request_id": "r"})
        if call.url.host == "api.x.ai":
            return httpx.Response(200, json=payload)
        downloads.append(str(call.url))
        assert call.url.host == "vidgen.x.ai" and "authorization" not in call.headers
        return httpx.Response(
            302, headers={"location": "https://another-host.invalid/out.mp4"}
        )

    mock_transport(monkeypatch, respond)
    premium.quote(pid, req)
    premium.submit(pid, req.request_id, premium.Authorization(authorized_cost_usd=0.6))
    with pytest.raises(ValueError, match="safely downloaded"):
        premium.collect(pid, req.request_id)
    assert not downloads
    payload["video"]["url"] = "https://vidgen.x.ai/media/take.mp4"
    with pytest.raises(ValueError, match="safely downloaded"):
        premium.collect(pid, req.request_id)
    assert len(downloads) == 1
    payload["video"]["respect_moderation"] = False
    assert premium.collect(pid, req.request_id)["status"] == "failed"
    assert not db.project(pid)["assets"] and len(downloads) == 1
