import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from studio import storage
from studio.api import app
from studio.credentials import save
from studio.regions import composite_region


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "_instance", None)
    monkeypatch.setenv("STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STUDIO_WORKER", "manual")
    monkeypatch.delenv("STUDIO_ACCESS_TOKEN", raising=False)
    with TestClient(app) as c:
        yield c


def test_draft_and_selective_coverage(client, monkeypatch):
    from studio import planning

    content = {
        "concept": "A morning ritual",
        "script": "INT. KITCHEN — MORNING",
        "characters": ["The kettle. Bronze and etched."],
        "beats": [
            {"title": "Glint", "action": "Light falls on the handle."},
            {"title": "Steam", "action": "Steam rises."},
        ],
    }
    monkeypatch.setattr(
        planning,
        "budgeted_suggestion",
        lambda *args: dict(
            provider="ollama", model="fixture", usage={}, after=json.dumps(content)
        ),
    )
    d = client.post(
        "/api/projects", json={"title": "Kettle", "duration": 20, "template": "product"}
    ).json()
    route = "/api/projects/" + d["id"]
    p = client.post(route + "/plans", json={"provider": "ollama"})
    assert p.status_code == 201, p.text
    assert client.get(route).json()["version"] == 1
    d = client.post(route + "/plans/" + p.json()["id"] + "/accept").json()
    assert len(d["shots"]) == 2 and d["script"] == content["script"]
    p = client.post(
        route + "/plans", json={"provider": "ollama", "shot_id": d["shots"][0]["id"]}
    ).json()
    again = client.post(route + "/plans/" + p["id"] + "/accept").json()
    assert len(again["shots"]) == 3 and again["shots"][2] == d["shots"][1]
    assert sum(s["duration"] for s in again["shots"]) == 20


def test_region_preserves_original(tmp_path):
    a = tmp_path / "ref.png"
    b = tmp_path / "replacement.png"
    Image.new("RGB", (10, 10), "red").save(a)
    Image.new("RGB", (20, 20), "blue").save(b)
    composite_region(b, a, (0.3, 0.3, 0.6, 0.7))
    with Image.open(b) as result:
        assert result.size == (10, 10)
        assert result.getpixel((3, 3)) == (0, 0, 255, 255)
        assert result.getpixel((6, 3)) == (255, 0, 0, 255)


def test_credential_rotation_and_redaction(client, monkeypatch, tmp_path):
    from studio.providers import ROUTES, _secret

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY_FILE", raising=False)
    monkeypatch.delenv("STUDIO_OPENAI_MODEL", raising=False)
    monkeypatch.delenv("STUDIO_OPENAI_PRICING", raising=False)
    monkeypatch.setenv("STUDIO_CREDENTIAL_DIR", str(tmp_path / "private"))
    save("openai", "fixture-secret", "fixture-model", 1, 3)
    assert _secret(ROUTES["openai"]) == "fixture-secret"
    assert (tmp_path / "private" / "openai.json").stat().st_mode & 0o077 == 0
    assert "fixture-secret" not in client.get("/api/providers").text
    save("openai", "rotated-test-key", "fixture-model", 1, 3)
    assert _secret(ROUTES["openai"]) == "rotated-test-key"


def test_operator_adapter_accepts_own_key_only(client, tmp_path, monkeypatch):
    from studio.providers import connectors, propose

    config = tmp_path / "adapters.json"
    config.write_text(
        json.dumps(
            [
                dict(
                    id="example",
                    label="Studio vendor",
                    base_url="https://inference.example/v1",
                    model="studio/1",
                )
            ]
        )
    )
    monkeypatch.setenv("STUDIO_ADAPTERS_FILE", str(config))
    monkeypatch.setenv("STUDIO_CREDENTIAL_DIR", str(tmp_path / "private"))
    save("example", "fixture-custom", "studio/1", 1, 2)
    assert any(
        r["id"] == "example" and r["configured"]
        for r in client.get("/api/providers").json()
    )

    def call(route, key, path, payload):
        assert (
            route.origin == "https://inference.example/v1"
            and key == "fixture-custom"
            and path == "/chat/completions"
        )
        return {
            "choices": [{"message": {"content": "Alt copy."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }

    monkeypatch.setattr(connectors, "_request", call)
    assert (
        propose("example", "/brief", "Original", "Shorten", {}, authorized_cost_usd=1)[
            "after"
        ]
        == "Alt copy."
    )


def test_generation_inputs_carry_linked_references_and_preserve_dialogue():
    from studio.ingredients import generation_inputs

    assets = [
        dict(id=k, media_type=m)
        for k, m in [
            ("key", "image/png"),
            ("turnaround", "image/png"),
            ("room", "audio/wav"),
        ]
    ]
    doc = dict(
        brief="Morning campaign",
        production={"continuity": "Keep the sun low."},
        assets=assets,
        entities=[
            dict(
                id="product",
                kind="product",
                name="Flask",
                description="Green steel",
                locked_attributes=["Gold seam"],
                asset_ids=["turnaround", "key", "room"],
            )
        ],
    )
    shot = dict(
        title="Hero",
        description="Pan left.",
        entity_ids=["product"],
        keyframe_id="key",
        voiceover={"tr": "Günaydın!"},
        composition={"9:16": "Center the label."},
    )
    image = generation_inputs(
        doc, shot, "image", "tr", "9:16", series_context="Day two"
    )
    assert image["references"] == ["key", "turnaround"]
    assert all(
        s in image["prompt"]
        for s in (
            "Pan left.",
            "Green steel",
            "Gold seam",
            "Center the label.",
            "Day two",
        )
    )
    assert generation_inputs(doc, shot, "video", "tr", "9:16")["references"] == ["key"]
    assert generation_inputs(doc, shot, "voice", "tr", "9:16") == {
        "prompt": "Günaydın!",
        "references": [],
    }


def test_studio_host_key_form_redaction_and_remote_restriction(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDIO_CREDENTIAL_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("STUDIO_WORKER", "manual")
    monkeypatch.setattr(storage, "_instance", None)
    for k in ("OPENAI_API_KEY", "OPENAI_API_KEY_FILE", "STUDIO_ACCESS_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    route = "/api/providers/openai/credential"
    key = "private-fixture-012345"
    values = dict(key=key, model="fixture-model", input_rate=2, output_rate=3)
    with TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)
    ) as local:
        assert local.put(route, json=values).status_code == 200
        assert local.get(route).json() == dict(managed=True, environment_override=False)
        assert key not in local.get("/api/providers").text
        for bad in (dict(values, input_rate=-1), dict(values, key={"oops": key})):
            reply = local.put(route, json=bad)
            assert reply.status_code == 422 and key not in reply.text
        assert local.delete(route).status_code == 200
        assert not local.get(route).json()["managed"]
    monkeypatch.setenv("STUDIO_ACCESS_TOKEN", "fixture-staff")
    with TestClient(
        app, base_url="https://studio.example", client=("192.0.2.11", 1234)
    ) as remote:
        reply = remote.put(
            route, headers={"Authorization": "Bearer fixture-staff"}, json=values
        )
        assert reply.status_code == 403
