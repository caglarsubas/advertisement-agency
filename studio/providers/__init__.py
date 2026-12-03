"""Single-workspace BYOK configuration, bounded quotes, and typed editorial proposals."""

import json
import math
import os
import re
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, TypedDict

from ..credentials import configuration
from . import connectors
from .assets import inspect_asset as inspect_asset
from .connectors import MAX_OUTPUT_TOKENS, SYSTEM, ProviderError, Route
from .connectors import ROUTES as ROUTES
from .editorial import edit


class Quote(TypedDict):
    provider: str
    model: str
    paid: bool
    input_token_bound: int
    output_token_bound: int
    max_cost_usd: float


class Usage(TypedDict):
    input_tokens: int | None
    output_tokens: int | None
    reported: bool
    estimated_cost_usd: float


class EditProposal(TypedDict):
    target: str
    before: str
    after: str
    summary: str
    provider: str
    model: str
    usage: Usage


def _route(provider: str) -> Route:
    routes = connectors.configured_routes()
    if provider not in routes:
        raise ProviderError("Unknown assistant provider.")
    return routes[provider]


def _enabled(route: Route) -> bool:
    value = os.getenv("STUDIO_ASSISTANT_PROVIDERS")
    return value is None or route.id in {item.strip() for item in value.split(",")}


def _model(route: Route) -> str:
    if route.id == "offline":
        return route.default_model
    model = (
        os.getenv("STUDIO_" + route.id.upper() + "_MODEL")
        or configuration(route.id).get("model")
        or route.default_model
    ).strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,127}", model) or ".." in model:
        raise ProviderError("Invalid configured model identifier.")
    if route.id == "ollama" and (
        model.casefold().endswith(("cloud", ":latest-cloud")) or "@" in model
    ):
        raise ProviderError("Select an installed local Ollama model.")
    if route.key_env and route.protocol == "native" and "/" in model:
        raise ProviderError("Hosted routes require a direct provider model ID.")
    return model


def _secret(route: Route) -> str:
    if not route.key_env:
        return ""
    key = os.getenv(route.key_env, "").strip()
    if not key and (path := os.getenv(route.key_env + "_FILE")):
        try:
            with Path(path).open("rb") as handle:
                key = handle.read(16385).decode().strip()
        except (OSError, UnicodeError):
            raise ProviderError(f"Unable to read {route.key_env}_FILE.") from None
    if not key:
        key = configuration(route.id).get("key", "")
    if (
        not key
        or len(key) > 16384
        or not key.isascii()
        or any(ord(c) <= 32 or ord(c) >= 127 for c in key)
    ):
        raise ProviderError(
            f"Configure {route.key_env} or its _FILE setting on the studio host."
        )
    return key


def _rates(route: Route, model: str) -> tuple[Decimal, Decimal]:
    if not route.key_env:
        return Decimal(0), Decimal(0)
    name = "STUDIO_" + route.id.upper() + "_PRICING"
    try:
        priced_model, input_rate, output_rate = (
            os.getenv(name) or configuration(route.id).get("pricing", "")
        ).split(",")
        rates = Decimal(input_rate.strip()), Decimal(output_rate.strip())
        if priced_model.strip() == model and all(
            r.is_finite() and 0 < r <= 10000 for r in rates
        ):
            return rates
    except (InvalidOperation, KeyError, ValueError):
        pass
    raise ProviderError(
        f"Configure {name} as model,input USD/million,output USD/million for the selected model."
    )


def providers() -> list[dict]:
    catalog = []
    for route in connectors.configured_routes().values():
        enabled = _enabled(route)
        model = route.default_model
        reason = None
        try:
            model = _model(route)
            _secret(route)
            _rates(route, model)
        except ProviderError as exc:
            reason = str(exc)
        catalog.append(
            {
                "id": route.id,
                "label": route.label,
                "model": model,
                "enabled": enabled,
                "configured": enabled and reason is None,
                "paid": bool(route.key_env),
                "env_var": route.key_env or None,
                "capabilities": ["text_edit", "text_alternatives"],
                "reason": reason,
                "status": "disabled"
                if not enabled
                else ("setup_required" if reason else "configured"),
            }
        )
    return catalog


def test_connection(provider: str) -> dict:
    route = _route(provider)
    try:
        _allow(route)
        model = _model(route)
        connectors.check_model(route, model, _secret(route))
        return {
            "provider": provider,
            "model": model,
            "ok": True,
            "message": "Offline editor available."
            if provider == "offline"
            else "Model metadata check passed.",
        }
    except ProviderError as exc:
        return {"provider": provider, "ok": False, "message": str(exc)}


def _allow(route: Route) -> None:
    if not _enabled(route):
        raise ProviderError("This provider is disabled by the studio operator.")


def _prompt(target: str, before: Any, instruction: str, project: dict) -> str:
    for value, limit in ((target, 256), (before, 24000), (instruction, 4000)):
        if not isinstance(value, str) or len(value) > limit:
            raise ProviderError(
                "Select an editable text field and keep the source and direction within their limits."
            )
    if not target.strip() or not instruction.strip():
        raise ProviderError("A target field and editing direction are required.")
    context = {
        name: project[name]
        for name in ("title", "format", "duration", "brief", "script", "series_context")
        if name in project
        and isinstance(project[name], (int, str))
        and project[name] != before
    }
    for key in context:
        if isinstance(context[key], str):
            context[key] = context[key][:2000]
    if isinstance(project.get("series_context"), str) and project["series_context"]:
        context["series_context"] = project["series_context"][:6000]
    return json.dumps(
        {
            "project": context,
            "target": target,
            "current_text": before,
            "editor_direction": instruction,
        },
        ensure_ascii=False,
    )


def _cost(tokens_in: int, tokens_out: int, rates: tuple[Decimal, Decimal]) -> float:
    amount = (tokens_in * rates[0] + tokens_out * rates[1]) / 1_000_000
    return float(amount.quantize(Decimal("0.000001"), rounding=ROUND_CEILING))


def _quote(
    route: Route, model: str, prompt: str, rates: tuple[Decimal, Decimal]
) -> Quote:
    # A byte per text token is deliberately conservative. Include protocol framing.
    input_bound = len(prompt.encode()) + len(SYSTEM.encode()) + 1024
    return {
        "provider": route.id,
        "model": model,
        "paid": bool(route.key_env),
        "input_token_bound": input_bound,
        "output_token_bound": MAX_OUTPUT_TOKENS,
        "max_cost_usd": _cost(input_bound, MAX_OUTPUT_TOKENS, rates),
    }


def estimate_proposal(
    provider: str, target: str, before: Any, instruction: str, project: dict
) -> Quote:
    route = _route(provider)
    _allow(route)
    model = _model(route)
    _secret(route)
    return _quote(
        route,
        model,
        _prompt(target, before, instruction, project),
        _rates(route, model),
    )


def propose(
    provider: str,
    target: str,
    before: Any,
    instruction: str,
    project: dict,
    *,
    authorized_cost_usd: float | None = None,
) -> EditProposal:
    route = _route(provider)
    _allow(route)
    model = _model(route)
    prompt = _prompt(target, before, instruction, project)
    key = _secret(route)
    rates = _rates(route, model)
    quote = _quote(route, model, prompt, rates)
    if route.key_env and (
        isinstance(authorized_cost_usd, bool)
        or not isinstance(authorized_cost_usd, (int, float))
        or not math.isfinite(authorized_cost_usd)
        or authorized_cost_usd < quote["max_cost_usd"]
    ):
        raise ProviderError(
            "This hosted edit requires explicit authorization covering the quoted maximum."
        )
    if provider == "offline":
        after, summary = edit(target, before, instruction, project)
        input_count = output_count = 0
    else:
        after, input_count, output_count = connectors.generate(
            route, model, key, prompt
        )
        summary = "Model-generated edit for the selected field."
    if not isinstance(after, str) or not after.strip() or len(after) > 24000:
        raise ProviderError("Provider returned no usable replacement text.")
    reported = all(type(n) is int and n >= 0 for n in (input_count, output_count))
    charge = (
        _cost(input_count, output_count, rates) if reported else quote["max_cost_usd"]
    )
    return {
        "provider": provider,
        "model": model,
        "target": target,
        "before": before,
        "after": after.strip(),
        "summary": summary,
        "usage": {
            "reported": reported,
            "input_tokens": input_count if reported else None,
            "output_tokens": output_count if reported else None,
            "estimated_cost_usd": charge,
        },
    }
