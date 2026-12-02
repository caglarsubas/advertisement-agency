import base64
from io import BytesIO

import pytest
from PIL import Image

import studio.providers as assistant
from studio.providers import connectors

PROJECT = {
    "title": "Workshop",
    "format": "ad",
    "brief": "Show the making of a mug.",
    "secrets": "private",
}


@pytest.fixture(autouse=True)
def isolate_provider_config(monkeypatch):
    monkeypatch.delenv("STUDIO_ASSISTANT_PROVIDERS", raising=False)
    for route in connectors.ROUTES.values():
        for key in (
            route.key_env,
            route.key_env + "_FILE",
            f"STUDIO_{route.id.upper()}_MODEL",
            f"STUDIO_{route.id.upper()}_PRICING",
        ):
            if key:
                monkeypatch.delenv(key, raising=False)


def configure(monkeypatch, provider):
    route = connectors.ROUTES[provider]
    monkeypatch.setenv(route.key_env, "tenant-demo-key")
    monkeypatch.setenv(
        "STUDIO_" + provider.upper() + "_PRICING", route.default_model + ",1,3"
    )


def test_offline_edits_and_registry():
    source = "A potter turns the clay. Steam rises. The cup is passed across the table."
    shortened = assistant.propose(
        "offline", "script", source, "Shorten the scene", PROJECT
    )
    assert (
        shortened["after"]
        == "A potter turns the clay. The cup is passed across the table."
    )
    assert (
        shortened["usage"]["estimated_cost_usd"] == 0 and shortened["before"] == source
    )
    assert assistant.propose(
        "offline", "script", source, "An alternate opening", PROJECT
    )["after"].startswith("The cup")
    assert assistant.propose(
        "offline", "script", source, 'Replace "potter" with "artist"', PROJECT
    )["after"].startswith("A artist")
    assert assistant.propose("offline", "script", "", "Make it warm", PROJECT)[
        "after"
    ].startswith("Soft light.")
    catalog = {p["id"]: p for p in assistant.providers()}
    assert set(catalog) == {"offline", "ollama", "openai", "anthropic", "xai", "gemini"}
    assert catalog["offline"]["configured"] and not catalog["xai"]["configured"]


@pytest.mark.parametrize(
    ("provider", "path", "body"),
    [
        (
            "openai",
            "/responses",
            {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "A new take."}],
                    }
                ],
                "usage": {"input_tokens": 12, "output_tokens": 8},
            },
        ),
        (
            "xai",
            "/responses",
            {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "A new take."}],
                    }
                ],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 3,
                    "total_tokens": 20,
                },
            },
        ),
        (
            "anthropic",
            "/messages",
            {
                "content": [
                    {"type": "thinking", "thinking": "omit"},
                    {"type": "text", "text": "A new take."},
                ],
                "usage": {"input_tokens": 12, "output_tokens": 8},
            },
        ),
        (
            "gemini",
            ":generateContent",
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": "omit"},
                                {"text": "A new take."},
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 12, "totalTokenCount": 20},
            },
        ),
    ],
)
def test_paid_route_shapes_and_cost(monkeypatch, provider, path, body):
    configure(monkeypatch, provider)
    sent = []

    def mock(route, key, endpoint, payload=None):
        assert (
            key == "tenant-demo-key"
            and endpoint.endswith(path)
            and "private" not in str(payload)
        )
        sent.append(payload)
        return body

    monkeypatch.setattr(connectors, "_request", mock)
    args = (provider, "script", "A hand lifts a cup.", "Vary the angle", PROJECT)
    bound = assistant.estimate_proposal(*args)["max_cost_usd"]
    for cap in (None, -1.0, float("inf"), True, bound / 2):
        with pytest.raises(ValueError, match="authorization"):
            assistant.propose(*args, authorized_cost_usd=cap)
    assert not sent
    result = assistant.propose(*args, authorized_cost_usd=bound)
    assert len(sent) == 1 and result["after"] == "A new take."
    assert result["usage"] == {
        "input_tokens": 12,
        "output_tokens": 8,
        "reported": True,
        "estimated_cost_usd": 0.000036,
    }
    assert "tenant-demo-key" not in str(result)


def test_cloud_key_file_allowlist_and_prices(tmp_path, monkeypatch):
    secret = tmp_path / "key"
    secret.write_text("real-looking-test-secret")
    monkeypatch.setenv("OPENAI_API_KEY_FILE", str(secret))
    monkeypatch.setenv("STUDIO_OPENAI_PRICING", "wrong-model,1,3")
    args = ("openai", "brief", "", "Write", PROJECT)
    with pytest.raises(ValueError, match="PRICING"):
        assistant.estimate_proposal(*args)
    monkeypatch.setenv("STUDIO_ASSISTANT_PROVIDERS", "offline")
    assert not assistant.test_connection("openai")["ok"]
    with pytest.raises(ValueError, match="disabled"):
        assistant.estimate_proposal(*args)
    assert "real-looking-test-secret" not in str(assistant.providers())


def test_missing_usage_reserves_full_quote(monkeypatch):
    configure(monkeypatch, "openai")
    monkeypatch.setattr(
        connectors, "generate", lambda *args: ("Replacement", None, None)
    )
    args = ("openai", "script", "current", "alternate", PROJECT)
    bound = assistant.estimate_proposal(*args)["max_cost_usd"]
    usage = assistant.propose(*args, authorized_cost_usd=bound)["usage"]
    assert not usage["reported"] and usage["estimated_cost_usd"] == bound


def test_ollama_rejects_remote_weights_and_no_auto_fallback(monkeypatch):
    calls = []

    def remote(route, key, path, payload=None):
        calls.append(path)
        return {"remote_host": "https://example.invalid"}

    monkeypatch.setattr(connectors, "_request", remote)
    with pytest.raises(ValueError, match="local model"):
        assistant.propose("ollama", "script", "A cup.", "alternate", PROJECT)
    assert calls == ["/api/show"]


def test_sanitizes_provider_errors(monkeypatch):
    import httpx

    def fail(*args, **kwargs):
        raise httpx.ConnectError("tenant-demo-key")

    monkeypatch.setattr(httpx.Client, "stream", fail)
    configure(monkeypatch, "gemini")
    status = assistant.test_connection("gemini")
    assert status["ok"] is False and "tenant-demo-key" not in str(status)


def test_multimodal_inspection(tmp_path, monkeypatch):
    ref = tmp_path / "cup.png"
    Image.new("RGB", (1600, 1200), "orange").save(ref)

    def chat(route, key, path, payload=None):
        if path == "/api/show":
            return {
                "details": {"parameter_size": "8B"},
                "model_info": {"backend": "local"},
                "capabilities": ["vision"],
            }
        assert route.id == "ollama" and not key
        sent = Image.open(
            BytesIO(base64.b64decode(payload["messages"][0]["images"][0]))
        )
        assert sent.size == (960, 720) and "color" in payload["messages"][0]["content"]
        return {"message": {"content": "Orange field."}}

    monkeypatch.setattr(connectors, "_request", chat)
    result = assistant.inspect_asset(ref, "image/png", "Describe the color")
    assert result["text"] == "Orange field." and result["scope"] == "One source image."
    monkeypatch.delenv("STUDIO_WHISPER_MODEL", raising=False)
    with pytest.raises(ValueError, match="WHISPER_MODEL"):
        assistant.inspect_asset(ref, "audio/wav")
