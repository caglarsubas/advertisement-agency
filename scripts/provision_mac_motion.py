"""Explicitly download and verify the three files used by the local Metal video worker."""

import argparse
import hashlib
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.workers.mac_motion import FILES, TINY_VAE, weight_manifest

CHUNK = 16 * 1024**2


def fetch(work):
    directory, url, name, size, offset = work
    end = min(size, offset + CHUNK) - 1
    fragment = directory / (name + ".part." + str(offset))
    if fragment.is_file() and fragment.stat().st_size == end - offset + 1:
        return
    req = Request(
        url + "?segment=" + str(offset), headers={"Range": f"bytes={offset}-{end}"}
    )
    for attempt in range(4):
        try:
            with urlopen(req, timeout=60) as resp:
                if (
                    resp.status != 206
                    or resp.headers.get("Content-Range")
                    != f"bytes {offset}-{end}/{size}"
                ):
                    raise OSError("Unexpected HTTP range")
                data = resp.read(end - offset + 2)
            if len(data) != end - offset + 1:
                raise OSError("Incomplete HTTP range")
            fragment.write_bytes(data)
            return
        except OSError:
            if attempt == 3:
                raise
            time.sleep(1 + attempt)


def provision(directory, workers, decoder):
    directory.mkdir(parents=True, exist_ok=True)
    manifest = (*FILES, TINY_VAE) if decoder == "both" else weight_manifest(decoder)
    for repo, rev, filename, size, digest in manifest:
        name = Path(filename).name
        target = directory / name
        if target.is_file() and target.stat().st_size == size:
            with target.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                    continue
        if repo == TINY_VAE[0]:
            url = f"https://raw.githubusercontent.com/{repo}/{rev}/{filename}"
            with urlopen(url, timeout=120) as source:
                data = source.read(size + 1)
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("Tiny video codec did not match its pinned SHA-256.")
            staged = directory / (name + ".assembling")
            staged.write_bytes(data)
            os.replace(staged, target)
            print("Verified", name, flush=True)
            continue
        url = f"https://huggingface.co/{repo}/resolve/{rev}/{filename}"
        starts = range(0, size, CHUNK)
        print("Downloading", name, size, "bytes", flush=True)
        with ThreadPoolExecutor(workers) as pool:
            for _ in pool.map(
                fetch, [(directory, url, name, size, pos) for pos in starts]
            ):
                pass
        staged = directory / (name + ".assembling")
        sh = hashlib.sha256()
        parts = [directory / (name + ".part." + str(i)) for i in starts]
        with staged.open("wb") as out:
            for part in parts:
                data = part.read_bytes()
                sh.update(data)
                out.write(data)
        if sh.hexdigest() != digest:
            staged.unlink(missing_ok=True)
            for part in parts:
                part.unlink()
            raise ValueError("Downloaded content failed SHA-256 for " + name)
        os.replace(staged, target)
        for part in parts:
            part.unlink()
        print("Verified", name, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 25), default=8)
    parser.add_argument("--decoder", choices=["fast", "full", "both"], default="fast")
    args = parser.parse_args()
    provision(args.directory.expanduser().resolve(), args.workers, args.decoder)
