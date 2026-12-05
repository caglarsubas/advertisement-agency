"""Fetch the three pinned local handoff detector models and verify their bytes."""

import argparse
import hashlib
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio.workers.handoff_tracking import MODELS, model_directory


def provision(destination: Path):
    destination.mkdir(parents=True, exist_ok=True)
    for name, (url, digest) in MODELS.items():
        target = destination / name
        if target.is_file():
            with target.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() == digest:
                    continue
        with NamedTemporaryFile(dir=destination, delete=False) as temp:
            scratch = Path(temp.name)
        try:
            h = hashlib.sha256()
            with (
                urlopen(
                    Request(url, headers={"User-Agent": "studio-handoff-tracker"}),
                    timeout=120,
                ) as response,
                scratch.open("wb") as output,
            ):
                while block := response.read(1024 * 1024):
                    output.write(block)
                    h.update(block)
            if h.hexdigest() != digest:
                raise ValueError(
                    f"Downloaded bytes for {name} differ from the pinned SHA-256."
                )
            os.replace(scratch, target)
        finally:
            scratch.unlink(missing_ok=True)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=model_directory())
    print(provision(parser.parse_args().destination))
