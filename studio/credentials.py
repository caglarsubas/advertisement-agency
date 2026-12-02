"""Studio-host BYOK administration. Secret values are read only from a hidden prompt."""

import argparse
import getpass
import json
import os
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

SUPPORTED = ("openai", "anthropic", "xai", "gemini")


def supported():
    from .providers.connectors import configured_routes

    return tuple(r.id for r in configured_routes().values() if r.key_env)


def directory():
    return Path(
        os.getenv(
            "STUDIO_CREDENTIAL_DIR",
            str(Path(os.getenv("STUDIO_DATA_DIR", "data")) / "credentials"),
        )
    ).resolve()


def configuration(provider):
    if provider not in supported():
        return {}
    path = directory() / f"{provider}.json"
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise ValueError("Stored connection must be a private regular file (0600).")
    with path.open() as handle:
        data = json.load(handle)
    return data


def save(provider, key, model, input_rate, output_rate):
    import re

    if provider not in supported() or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", model
    ):
        raise ValueError("Unknown provider or invalid model ID")
    if (
        not key
        or len(key) > 16384
        or not key.isascii()
        or any(ord(c) <= 32 or ord(c) >= 127 for c in key)
    ):
        raise ValueError("Invalid API key")
    try:
        rates = [Decimal(str(r)) for r in (input_rate, output_rate)]
        if not all(r.is_finite() and 0 < r <= 10000 for r in rates):
            raise ValueError("Use positive finite rates per million tokens")
    except InvalidOperation as exc:
        raise ValueError("Invalid input or output price") from exc
    root = directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as out:
        json.dump(
            dict(key=key, model=model, pricing=f"{model},{rates[0]},{rates[1]}"), out
        )
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, root / (provider + ".json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    for action in ("set", "test", "remove"):
        cmd = subs.add_parser(action)
        cmd.add_argument("provider", choices=supported())
        if action == "set":
            cmd.add_argument("--model", required=True)
            cmd.add_argument("--input-rate", required=True)
            cmd.add_argument("--output-rate", required=True)
    args = parser.parse_args()
    if args.action == "set":
        save(
            args.provider,
            getpass.getpass("Provider API key: ").strip(),
            args.model,
            args.input_rate,
            args.output_rate,
        )
        print("Connection saved on the studio host.")
    elif args.action == "remove":
        (directory() / (args.provider + ".json")).unlink(missing_ok=True)
        print(
            "Studio-managed key removed. Revoke the key at its issuer to invalidate other copies."
        )
    else:
        from .providers import test_connection

        result = test_connection(args.provider)
        print(result["message"])
        return 0 if result["ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
