"""Private studio-host credential management for the Connections screen."""

import ipaddress
import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from .credentials import configuration, directory, save, supported
from .providers.connectors import configured_routes

router = APIRouter(prefix="/api/providers")


def local_admin(request):
    try:
        return ipaddress.ip_address(
            request.client.host
        ).is_loopback and request.url.hostname in {"localhost", "127.0.0.1", "::1"}
    except (ValueError, AttributeError):
        return False


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: SecretStr
    model: str = Field(min_length=1, max_length=128)
    input_rate: float = Field(gt=0, le=10000)
    output_rate: float = Field(gt=0, le=10000)


def host_control(provider, request):
    if not local_admin(request):
        raise HTTPException(403, "Manage credentials on the studio host.")
    if provider not in supported():
        raise HTTPException(404, "Unknown hosted route.")
    route = configured_routes()[provider]
    return bool(os.getenv(route.key_env) or os.getenv(route.key_env + "_FILE"))


@router.get("/{provider}/credential")
def status(provider: str, request: Request):
    overridden = host_control(provider, request)
    return {
        "managed": bool(configuration(provider)),
        "environment_override": overridden,
    }


@router.put("/{provider}/credential")
async def set_credential(provider: str, request: Request):
    if host_control(provider, request):
        raise HTTPException(
            409, "This provider key is configured in the host environment."
        )
    # Report validation errors without returning any portion of the submitted secret.
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "Send connection settings as JSON.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 20000:
            raise HTTPException(413, "Connection settings are too large.")
        raw.extend(chunk)
    try:
        data = Connection.model_validate_json(raw)
    except ValidationError as exc:
        raise HTTPException(
            422, "Enter a key, model and two positive token prices."
        ) from exc
    save(
        provider,
        data.key.get_secret_value(),
        data.model,
        data.input_rate,
        data.output_rate,
    )
    return {"managed": True}


@router.delete("/{provider}/credential")
def remove_credential(provider: str, request: Request):
    host_control(provider, request)
    (directory() / (provider + ".json")).unlink(missing_ok=True)
    return {"managed": False}
