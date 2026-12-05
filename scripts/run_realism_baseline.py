"""Run a frozen local video baseline with a durable checkpoint after every scenario."""

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import tempfile
import time

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CATALOG = Path(__file__).with_name("realism_scenarios.json")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _encode(obj):
    return (
        json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False)
        + "\n"
    ).encode()


def _sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _save(path, obj):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(_encode(obj))
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _load(path):
    return json.loads(path.read_bytes())


@contextmanager
def _locked(directory):
    with (directory / ".runner.lock").open("a+b") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("A worker already owns this run.") from exc
        yield


def _db(root, *, create=False):
    dbfile = root / "run.sqlite3"
    if not create and not dbfile.exists():
        raise ValueError("No initialized run in that directory.")
    conn = sqlite3.connect(dbfile, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _init(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS control (
            id INTEGER PRIMARY KEY CHECK (id = 1), manifest_sha256 TEXT NOT NULL,
            total INTEGER NOT NULL, status TEXT NOT NULL, stop_requested INTEGER NOT NULL,
            current_case TEXT, stage TEXT, error TEXT, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS stop_requests (seq INTEGER PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS terminal (
            case_id TEXT PRIMARY KEY, outcome TEXT NOT NULL, receipt_sha256 TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS errors (
            case_id TEXT NOT NULL, stage TEXT NOT NULL, message TEXT NOT NULL,
            elapsed_seconds REAL NOT NULL, occurred_at TEXT NOT NULL
        );
    """)


def _load_catalog():
    cases = _load(CATALOG)
    counts = {}
    seen = set()
    for c in cases:
        key = c["id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", key) or key in seen:
            raise ValueError(f"Unsafe or duplicate scenario ID: {key!r}")
        if not all(
            isinstance(c[k], str) and c[k].strip() for k in ("family", "prompt", "cue")
        ):
            raise ValueError(f"Incomplete scenario: {key}")
        seen.add(key)
        split = counts.setdefault(c["family"], {})
        split[c["split"]] = split.get(c["split"], 0) + 1
    if len(counts) != 12 or any(
        v != {"development": 2, "holdout": 10} for v in counts.values()
    ):
        raise ValueError(
            "Expected 12 families with 2 development and 10 held-out cases each."
        )
    return cases


def _manifest(cases, config):
    return dict(
        schema_version=1,
        catalog_sha256=hashlib.sha256(_encode(cases)).hexdigest(),
        configuration=config,
        scenarios=cases,
    )


def _seed(case_id):
    return (
        int.from_bytes(hashlib.sha256(case_id.encode()).digest()[:4], "big")
        & 0x7FFFFFFF
    )


def _verify_generation(case_dir, case_id, digest):
    base = case_dir / "generation"
    receipt = _load(base / "metadata.json")
    if (
        receipt.get("case_id") != case_id
        or receipt.get("manifest_sha256") != digest
        or receipt.get("seed") != _seed(case_id)
        or receipt.get("sha256") != _sha(base / "take.mp4")
    ):
        raise ValueError(f"Generation checkpoint mismatch for {case_id}.")
    return receipt


def _verify_terminal(case_dir, case_id, digest, outcome):
    name = "review.json" if outcome == "reviewed" else "failure.json"
    path = case_dir / name
    receipt = _load(path)
    if receipt.get("case_id") != case_id or receipt.get("manifest_sha256") != digest:
        raise ValueError(f"Scenario checkpoint mismatch for {case_id}.")
    if outcome == "reviewed" or (case_dir / "generation").exists():
        generation = _verify_generation(case_dir, case_id, digest)
        if outcome == "reviewed" and (
            receipt.get("video_sha256") != generation["sha256"]
            or receipt.get("generation_receipt_sha256")
            != _sha(case_dir / "generation" / "metadata.json")
        ):
            raise ValueError(
                f"Reviewed video or generation receipt mismatch for {case_id}."
            )
    return _sha(path)


def _finish(conn, case_id, outcome, checksum):
    with conn:
        conn.execute(
            "INSERT INTO terminal VALUES (?,?,?)", (case_id, outcome, checksum)
        )
        conn.execute(
            """UPDATE control SET current_case=NULL,stage=NULL,error=NULL,updated_at=?
                        WHERE id=1""",
            (_now(),),
        )


def _snapshot(conn):
    row = conn.execute("SELECT * FROM control WHERE id=1").fetchone()
    if row is None:
        return {
            "status": "initializing",
            "stop_requested": bool(
                conn.execute("SELECT count(*) FROM stop_requests").fetchone()[0]
            ),
        }
    out = dict(row)
    del out["id"]
    outcomes = dict(
        conn.execute("SELECT outcome,count(*) FROM terminal GROUP BY outcome")
    )
    out["reviewed"] = outcomes.get("reviewed", 0)
    out["failed"] = outcomes.get("failed", 0)
    out["completed"] = sum(outcomes.values())
    out["remaining"] = out["total"] - out["completed"]
    out["stop_requested"] = bool(out["stop_requested"])
    return out


def status(root):
    with closing(_db(root)) as conn, conn:
        conn.execute("BEGIN")
        result = _snapshot(conn)
    if result["status"] == "running":
        try:
            with _locked(root):
                result["status"] = "interrupted"
        except ValueError:
            pass
    return result


def stop(root):
    with closing(_db(root)) as conn, conn:
        conn.execute("INSERT INTO stop_requests DEFAULT VALUES")
        conn.execute(
            """UPDATE control SET stop_requested=1,updated_at=?
                        WHERE id=1 AND status!='complete'""",
            (_now(),),
        )
        return _snapshot(conn)


def _bind(root, conn, manifest, resume):
    path = root / "manifest.json"
    digest = hashlib.sha256(_encode(manifest)).hexdigest()
    record = conn.execute("SELECT * FROM control WHERE id=1").fetchone()
    if record and not resume:
        raise ValueError("Run already initialized; use resume.")
    if resume and not record:
        raise ValueError("No initialized run to resume.")
    if record and record["manifest_sha256"] != digest:
        raise ValueError(
            "Frozen catalog or worker configuration changed; restore the original configuration."
        )
    if path.exists():
        if _sha(path) != digest:
            raise ValueError("Frozen manifest differs from the requested run.")
    elif record:
        raise ValueError("Frozen manifest is missing.")
    else:
        _save(path, manifest)
    if not record:
        with conn:
            conn.execute(
                "INSERT INTO control VALUES (1,?,?,'ready',0,NULL,NULL,NULL,?)",
                (digest, len(manifest["scenarios"]), _now()),
            )
    return digest, record


def _claim(conn, case_id, signal_stop, *, stage="generation"):
    # The short transaction gives stop and the start of the next case a defined order.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        requested = conn.execute(
            "SELECT stop_requested FROM control WHERE id=1"
        ).fetchone()[0]
        if requested or signal_stop:
            conn.execute(
                """UPDATE control SET status='paused',stop_requested=1,
                            current_case=NULL,stage=NULL,updated_at=? WHERE id=1""",
                (_now(),),
            )
            return False
        conn.execute(
            """UPDATE control SET status='running',current_case=?,stage=?,
                        error=NULL,updated_at=? WHERE id=1""",
            (case_id, stage, _now()),
        )
        return True


class WorkerFailed(Exception):
    def __init__(self, stage, elapsed, cause):
        super().__init__(f"{type(cause).__name__}: {cause}"[:1800])
        self.stage = stage
        self.elapsed = elapsed


def _invoke(stage, func, *args):
    started = time.monotonic()
    try:
        data = func(*args)
    except Exception as exc:
        raise WorkerFailed(stage, time.monotonic() - started, exc) from exc
    return data, time.monotonic() - started


def _process(root, conn, case, digest, worker, config):
    case_id = case["id"]
    case_dir = root / "cases" / case_id
    case_dir.mkdir(exist_ok=True, parents=True)
    for outcome, filename in (("reviewed", "review.json"), ("failed", "failure.json")):
        if (case_dir / filename).exists():
            # A crash may have landed after the receipt fsync but before its DB commit.
            checksum = _verify_terminal(case_dir, case_id, digest, outcome)
            _finish(conn, case_id, outcome, checksum)
            return

    base = case_dir / "generation"
    if base.exists():
        receipt = _verify_generation(case_dir, case_id, digest)
        worker.validate_generation(config, receipt["metadata"])
    else:
        with tempfile.TemporaryDirectory(dir=case_dir, prefix=".pending-") as tmp:
            staged = Path(tmp)
            movie = staged / "take.mp4"
            seed = _seed(case_id)
            metadata, elapsed = _invoke(
                "generation", worker.generate, case, movie, seed
            )
            if not movie.is_file() or not movie.stat().st_size:
                raise WorkerFailed(
                    "generation", elapsed, ValueError("Worker produced no video.")
                )
            with movie.open("rb") as stream:
                os.fsync(stream.fileno())
            movie_hash = _sha(movie)
            try:
                worker.validate_generation(config, metadata)
                if metadata.get("sha256") != movie_hash or metadata.get("seed") != seed:
                    raise ValueError(
                        "Generator returned different video bytes or seed."
                    )
            except ValueError as exc:
                raise WorkerFailed("generation", elapsed, exc) from exc
            receipt = dict(
                manifest_sha256=digest,
                case_id=case_id,
                seed=seed,
                sha256=movie_hash,
                generation_seconds=elapsed,
                generated_at=_now(),
                metadata=metadata,
            )
            _save(staged / "metadata.json", receipt)
            os.replace(staged, base)
            _sync_dir(case_dir)
    with conn:
        conn.execute(
            "UPDATE control SET stage='review',updated_at=? WHERE id=1", (_now(),)
        )
    result, elapsed = _invoke("review", worker.review, case, base / "take.mp4")
    try:
        worker.validate_review(config, result)
    except ValueError as exc:
        raise WorkerFailed("review", elapsed, exc) from exc
    path = case_dir / "review.json"
    _save(
        path,
        dict(
            manifest_sha256=digest,
            case_id=case_id,
            video_sha256=receipt["sha256"],
            generation_receipt_sha256=_sha(base / "metadata.json"),
            reviewed_at=_now(),
            review_seconds=elapsed,
            review=result,
        ),
    )
    _finish(conn, case_id, "reviewed", _sha(path))


def _skip_failure(root, conn, record, digest):
    if (
        not record
        or record["status"] != "error"
        or record["stage"] not in ("generation", "review")
    ):
        raise ValueError("--skip-failed requires a recorded worker error.")
    case_id = record["current_case"]
    case_dir = root / "cases" / case_id
    path = case_dir / "failure.json"
    last = conn.execute(
        "SELECT * FROM errors WHERE case_id=? ORDER BY rowid DESC LIMIT 1", (case_id,)
    ).fetchone()
    receipt = dict(manifest_sha256=digest, disposition="explicit_skip", **dict(last))
    if path.exists():
        if _load(path) != receipt:
            raise ValueError(f"Existing failure receipt changed for {case_id}.")
    else:
        _save(path, receipt)
    checksum = _verify_terminal(case_dir, case_id, digest, "failed")
    _finish(conn, case_id, "failed", checksum)


def run(
    root,
    cases,
    worker,
    *,
    resume=False,
    skip_failed=False,
    limit=None,
    stopping=lambda: False,
):
    if limit is not None and limit < 1:
        raise ValueError("--limit must be at least 1.")
    if not resume:
        root.mkdir(parents=True, exist_ok=True)
    if not root.is_dir():
        raise ValueError("Run directory does not exist.")
    with _locked(root), closing(_db(root, create=not resume)) as conn:
        _init(conn)
        # Clear only earlier requests on an explicitly authorized resume. A concurrent
        # stop during preflight, verification or inference stays active.
        at_launch = (
            conn.execute("SELECT coalesce(max(seq), 0) FROM stop_requests").fetchone()[
                0
            ]
            if resume
            else 0
        )
        manifest = _manifest(cases, worker.configuration())
        digest, previous = _bind(root, conn, manifest, resume)
        with conn:
            conn.execute(
                """UPDATE control SET stop_requested=(
                SELECT EXISTS(SELECT 1 FROM stop_requests WHERE seq>?)
            ) WHERE id=1""",
                (at_launch,),
            )
        done = {}
        for row in conn.execute("SELECT * FROM terminal"):
            case_id, outcome, checksum = row
            if (
                _verify_terminal(root / "cases" / case_id, case_id, digest, outcome)
                != checksum
            ):
                raise ValueError(f"Terminal receipt changed for {case_id}.")
            done[case_id] = outcome
        if skip_failed:
            _skip_failure(root, conn, previous, digest)
            done[previous["current_case"]] = "failed"

        count = 0
        for case in cases:
            case_id = case["id"]
            if case_id in done:
                continue
            if not _claim(
                conn, case_id, stopping() or (limit is not None and count >= limit)
            ):
                return _snapshot(conn)
            try:
                _process(root, conn, case, digest, worker, manifest["configuration"])
            except WorkerFailed as exc:
                with conn:
                    conn.execute(
                        "INSERT INTO errors VALUES (?,?,?,?,?)",
                        (case_id, exc.stage, str(exc), exc.elapsed, _now()),
                    )
                    conn.execute(
                        """UPDATE control SET status='error',stage=?,error=?,updated_at=?
                                    WHERE id=1""",
                        (exc.stage, str(exc), _now()),
                    )
                return _snapshot(conn)
            count += 1
        with conn:
            conn.execute(
                """UPDATE control SET status='complete',stop_requested=0,current_case=NULL,
                            stage=NULL,error=NULL,updated_at=? WHERE id=1""",
                (_now(),),
            )
        return _snapshot(conn)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "resume", "stop", "status"))
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument(
        "--limit", type=int, help="Pause after this many newly processed scenarios."
    )
    parser.add_argument(
        "--skip-failed",
        action="store_true",
        help="On resume, record the last worker error as a terminal failure.",
    )
    args = parser.parse_args()
    root = args.run_dir.resolve()
    if args.skip_failed and args.command != "resume":
        parser.error("--skip-failed applies only to resume.")
    if args.limit is not None and args.command not in ("run", "resume"):
        parser.error("--limit applies only to run or resume.")
    try:
        if args.command in ("run", "resume"):
            from studio.workers import realism_baseline

            interrupted = False

            def request_stop(signum, frame):
                nonlocal interrupted
                interrupted = True

            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, request_stop)
            result = run(
                root,
                _load_catalog(),
                realism_baseline,
                resume=args.command == "resume",
                skip_failed=args.skip_failed,
                limit=args.limit,
                stopping=lambda: interrupted,
            )
        else:
            result = stop(root) if args.command == "stop" else status(root)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
    return 1 if args.command in ("run", "resume") and result["status"] == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
