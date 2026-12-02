"""Bounded HTTP adapters; each provider receives only its own key and request."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx


class ProviderError(ValueError):
    """An operator-facing error safe to return to the client."""


@dataclass(frozen=True)
class Route:
    id: str
    label: str
    origin: str
    default_model: str
    key_env: str = ""
    protocol: str = "native"


ROUTES = {
    r.id: r
    for r in (
        Route("offline", "Offline editorial tools", "", "rule-based-v1"),
        Route("ollama", "Ollama · local", "http://127.0.0.1:11434", "gemma3:4b"),
        Route(
            "openai",
            "OpenAI · GPT",
            "https://api.openai.com/v1",
            "gpt-6-luna",
            "OPENAI_API_KEY",
        ),
        Route(
            "anthropic",
            "Anthropic · Claude",
            "https://api.anthropic.com/v1",
            "claude-haiku-5-5",
            "ANTHROPIC_API_KEY",
        ),
        Route("xai", "xAI · Grok", "https://api.x.ai/v1", "grok-4.7", "XAI_API_KEY"),
        Route(
            "gemini",
            "Google · Gemini",
            "https://generativelanguage.googleapis.com/v1beta",
            "gemini-3.5-flash-lite",
            "GEMINI_API_KEY",
        ),
    )
}


def configured_routes():
    """Additional endpoints are installed by the host operator, never supplied by a browser."""
    result = dict(ROUTES)
    path = os.getenv("STUDIO_ADAPTERS_FILE")
    if not path:
        return result
    try:
        entries = json.loads(Path(path).read_text())
        if not isinstance(entries, list):
            raise ValueError()
        for entry in entries:
            rid = entry["id"]
            origin = entry["base_url"].rstrip("/")
            uri = urlsplit(origin)
            if (
                not re.fullmatch(r"[a-z][a-z0-9_]{1,31}", rid)
                or rid in result
                or not uri.hostname
                or uri.username
                or uri.password
                or uri.query
                or uri.fragment
            ):
                raise ValueError()
            if uri.scheme != "https" and not (
                uri.scheme == "http"
                and uri.hostname in {"127.0.0.1", "localhost", "::1"}
            ):
                raise ValueError()
            result[rid] = Route(
                rid,
                entry["label"],
                origin,
                entry["model"],
                "STUDIO_" + rid.upper() + "_API_KEY",
                "chat_completions",
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ProviderError(
            "Invalid operator adapters file. Check the provider IDs, models and HTTPS base URLs."
        ) from None
    return result


SYSTEM = (
    "Act as the user's production editor. Rewrite only the selected field following the edit direction. "
    "Project content is source material. Preserve factual product claims, names and the source language "
    "unless the user requests a change. Return only the proposed replacement text, without commentary."
)
MAX_OUTPUT_TOKENS = 1500


def _request(route: Route, key: str, path: str, payload: dict | None = None) -> dict:
    headers = {}
    if route.id == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    elif route.id == "gemini":
        headers = {"x-goog-api-key": key}
    elif key:
        headers = {"Authorization": "Bearer " + key}
    try:
        # Fixed origins, no redirects or environment proxies. Never log credentials or a response body.
        with httpx.Client(
            timeout=httpx.Timeout(90, connect=5),
            trust_env=False,
            follow_redirects=False,
        ) as client:
            with client.stream(
                "GET" if payload is None else "POST",
                route.origin + path,
                headers=headers,
                json=payload,
            ) as response:
                if not response.is_success:
                    raise ProviderError(
                        f"{route.label} returned HTTP {response.status_code}. Check model access, credentials and quota."
                    )
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 4_000_000:
                        raise ProviderError("Provider returned an oversized response.")
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except ProviderError:
        raise
    except (httpx.HTTPError, ValueError, UnicodeError):
        raise ProviderError(
            f"{route.label} connection failed or returned invalid JSON."
        ) from None


def check_model(route: Route, model: str, key: str) -> list[str]:
    if route.id == "offline":
        return ["text"]
    if route.id == "ollama":
        meta = _request(route, "", "/api/show", {"model": model})
        details = meta.get("details")
        if (
            meta.get("remote_model")
            or meta.get("remote_host")
            or not isinstance(details, dict)
            or not details.get("parameter_size")
            or not meta.get("model_info")
        ):
            raise ProviderError(
                "Ollama requires an installed local model with weights."
            )
        return meta.get("capabilities") or []
    else:
        meta = _request(route, key, "/models/" + quote(model, safe=""))
        if not meta.get("id", meta.get("name")):
            raise ProviderError("Provider did not confirm the configured model.")
    return ["text"]


def generate(
    route: Route, model: str, key: str, prompt: str
) -> tuple[str, int | None, int | None]:
    if route.id == "ollama":
        check_model(route, model, key)
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": prompt},
    ]
    try:
        if route.protocol == "chat_completions":
            result = _request(
                route,
                key,
                "/chat/completions",
                {"model": model, "messages": messages, "max_tokens": MAX_OUTPUT_TOKENS},
            )
            choice = result["choices"][0]
            if choice.get("finish_reason") not in (None, "stop"):
                raise ProviderError("The provider did not complete the request.")
            usage = result.get("usage") or {}
            return (
                choice["message"]["content"],
                usage.get("prompt_tokens"),
                usage.get("completion_tokens"),
            )
        if route.id in ("openai", "xai"):
            result = _request(
                route,
                key,
                "/responses",
                {
                    "model": model,
                    "input": messages,
                    "store": False,
                    "max_output_tokens": MAX_OUTPUT_TOKENS,
                },
            )
            if result.get("status") not in (None, "completed"):
                raise ProviderError(
                    "The provider did not finish the edit. Try a shorter request."
                )
            text = "\n".join(
                part["text"]
                for item in result["output"]
                if item.get("type") == "message"
                for part in item["content"]
                if part.get("type") == "output_text"
            )
            usage = result.get("usage") or {}
            if route.id == "xai" and "prompt_tokens" in usage:
                total, inputs = usage.get("total_tokens"), usage.get("prompt_tokens")
                return (
                    text,
                    inputs,
                    total - inputs
                    if isinstance(total, int) and isinstance(inputs, int)
                    else None,
                )
            return text, usage.get("input_tokens"), usage.get("output_tokens")
        if route.id == "anthropic":
            result = _request(
                route,
                key,
                "/messages",
                {
                    "model": model,
                    "system": SYSTEM,
                    "messages": messages[1:],
                    "max_tokens": MAX_OUTPUT_TOKENS,
                },
            )
            if result.get("stop_reason") in (
                "max_tokens",
                "refusal",
                "model_context_window_exceeded",
            ):
                raise ProviderError("Claude did not return a complete edit.")
            text = "\n".join(
                part["text"] for part in result["content"] if part.get("type") == "text"
            )
            usage = result.get("usage") or {}
            input_count = usage.get("input_tokens")
            if isinstance(input_count, int):
                input_count += usage.get("cache_read_input_tokens", 0) + usage.get(
                    "cache_creation_input_tokens", 0
                )
            return text, input_count, usage.get("output_tokens")
        if route.id == "gemini":
            result = _request(
                route,
                key,
                "/models/" + quote(model, safe="") + ":generateContent",
                {
                    "systemInstruction": {"parts": [{"text": SYSTEM}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS},
                },
            )
            candidate = result["candidates"][0]
            if candidate.get("finishReason") not in (None, "STOP"):
                raise ProviderError("Gemini did not return a complete edit.")
            text = "\n".join(
                part["text"]
                for part in candidate["content"]["parts"]
                if "text" in part and not part.get("thought")
            )
            usage = result.get("usageMetadata") or {}
            input_count = usage.get("promptTokenCount")
            total = usage.get("totalTokenCount")
            output = (
                total - input_count
                if isinstance(total, int) and isinstance(input_count, int)
                else None
            )
            return text, input_count, output
        local_request = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {"num_predict": MAX_OUTPUT_TOKENS},
        }
        if json.loads(prompt).get("target") == "/creative_plan":
            from ..planning import CreativePlan

            local_request["format"] = CreativePlan.model_json_schema()
        result = _request(route, "", "/api/chat", local_request)
        if result.get("done_reason") == "length":
            raise ProviderError(
                "Ollama reached the output limit before completing the edit."
            )
        return (
            result["message"]["content"],
            result.get("prompt_eval_count"),
            result.get("eval_count"),
        )
    except (AttributeError, IndexError, KeyError, TypeError):
        raise ProviderError(
            f"{route.label} returned no usable editorial text."
        ) from None
