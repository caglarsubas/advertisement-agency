# Run the local physical realism baseline

The baseline covers 144 scenarios across 12 families, with 24 development and 120 held-out scenarios. Each brief requests a five-second widescreen video. The local Wan worker generates silent takes and the local Ollama reviewer inspects the delivered frames against the scenario cue. Independent editors supply the acceptance labels and reference controls for the roadmap scorecard. The separate café qualification uses its original sound. [Study design](ROADMAP.md#physical-realism-production-plan)

## Start and inspect

Run these commands from the repository root with the local workers configured in `.env.local`. Keep using the **same run directory** for status, stop and resume. For a new study, choose an unused directory under `data/realism-baseline/`.

```sh
run_dir=data/realism-baseline/2026-12-05-local
uv run --no-sync --env-file .env.local python scripts/run_realism_baseline.py run --run-dir "$run_dir"
```

The worker runs one scenario at a time. From another terminal, inspect the queue or request a stop after the current scenario.

```sh
run_dir=data/realism-baseline/2026-12-05-local
uv run --no-sync python scripts/run_realism_baseline.py status --run-dir "$run_dir"
uv run --no-sync python scripts/run_realism_baseline.py stop --run-dir "$run_dir"
```

To see generation, review and failure counts for each family and split, run `python3 scripts/realism_progress.py --run-dir "$run_dir"`. It reads the saved checkpoints and can run while the worker is active.

## Stop and resume

A normal stop lets the current generation and review finish. The worker saves the result and exits before claiming another scenario. Check status to distinguish a pending stop from a stopped worker. Resume explicitly when ready.

```sh
uv run --no-sync --env-file .env.local python scripts/run_realism_baseline.py resume --run-dir "$run_dir"
```

To run a bounded batch, append `--limit 1` to `run` or `resume` for one new scenario. A second worker cannot claim the same run while the first owns it. After interruption, resume reuses a committed take if its review was unfinished. An interrupted generation without a committed video must be generated again. Keep the whole run directory together when backing up or moving it.

On a worker error, inspect the recorded stage and message, resolve the underlying issue, and resume. If an operator chooses to advance past a scenario that consistently fails, use `resume --skip-failed` and retain the failure in the study denominator.

## Evidence

The manifest pins the briefs, their splits and model configuration. Per-scenario artifacts include the take, its generation metadata and checksum, and frame-level review evidence. A completed checkpoint establishes that the worker processed the scenario. An editor still needs the actual footage and a blinded review to assess whether the requested physical action was credible.
