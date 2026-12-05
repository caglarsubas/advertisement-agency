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

## Rescore a completed v4 baseline

The visual reviewer records the starting state, event and final state with native frame numbers. Visible omissions produce structured findings. Occluded or unreadable actions stay unverified. A repair with an unresolved action cannot replace the retained take even if its measured defect ratio falls.

The rescore worker verifies each original MP4 and both stored receipts against the completed baseline. It reuses the original eight-frame observations and runs the current whole-shot visual review on frames decoded from that MP4. It stores the resulting evidence, video digest and source review digest in a separate study directory.

```sh
source_dir=data/realism-baseline/2026-12-05-local
score_dir=data/realism-rescore/2026-12-05-local-v5
uv run --no-sync --env-file .env.local python scripts/rescore_realism_baseline.py run --source "$source_dir" --output "$score_dir"
```

Use `status --output "$score_dir"` to inspect progress or `stop --output "$score_dir"` to stop after the current clip. Resume with `resume --source "$source_dir" --output "$score_dir"`. A resumed study verifies the frozen reviewer code, weights and input receipts before evaluating more clips. Run and resume accept `--limit` for a bounded batch.

To measure detection, compare each structured finding with the physical issue in the frozen reference labels. An unrelated alert in the same clip earns no credit for that issue.

## Track hands and cups on native frames

For a cup handoff, a provisioned worker detects the cup, people, body wrists and hand landmarks on each displayed frame. The event reviewer follows a particular cup and two working hands through approach, contact, giver withdrawal and receiver-only carry. The saved tracks include the source SHA-256, native timestamps, model digests and an observation for each frame. Missing localizations stay visible in the record. The tracked event verdict applies to the transfer; existing scene and temporal findings still apply to the shot.

Install the local CPU worker with Python 3.12, provision the pinned detector weights, then compare a filmed handoff with a failed take. A successful qualification requires a supported positive and a localized contradiction on the negative.

```sh
uv sync --locked --python 3.12 --extra handoff-tracking
uv run --no-sync python scripts/provision_handoff_tracking.py
uv run --no-sync --env-file .env.local python scripts/qualify_handoff.py --tracked \
  --positive "$filmed_clip" --negative "$failed_clip" --output "$qualification_json"
```

A separately provisioned interpreter can be selected with `STUDIO_HANDOFF_TRACKER_PYTHON`. With the three weights present in the configured model directory, eligible cup handoff reviews use tracking automatically. Set `STUDIO_HANDOFF_TRACKER_MODELS` to use another directory, or `STUDIO_TRACK_CUP_HANDOFF=0` to select the earlier sampled handoff reviewer. When the tracker sees no distinct pair of working hands, the existing local Ollama vision reviewer checks sampled full frames for evidence of incompatible framing. A missed detection alone leaves the transfer unverified.

To compare a completed whole-shot rescore with this stage:

```sh
uv run --no-sync --env-file .env.local python scripts/rescore_tracked_handoffs.py run \
  --source "$source_dir" --prior "$score_dir" --output "$tracked_dir"
```

The command verifies each original video and prior review receipt. It runs the new stage where the brief asks for a cup handoff, and keeps the existing review for other briefs. Use `status` or `stop` with `--output`, and `resume` with the original run arguments. For an experimental detector that has failed its controls, `--diagnostic-only` records evidence without replacing the prior verdict.

## Fresh review across failure families

Use the full review command to compare reviewer versions on the same delivered footage. Each case starts from its original MP4 and production brief. The run decodes the video again, reviews every eight-frame window, measures changes in local object appearance and compares the observed action with the requested cue. A provisioned cup tracker runs on eligible handoffs. An observer describes the pixels before seeing the brief. The review receipt retains that inventory, the comparison and its cited frames.

```sh
source_dir=data/realism-baseline/2026-12-05-local
fresh_dir=data/realism-rescore/2026-12-05-fresh-families

uv run --no-sync --env-file .env.local python scripts/run_fresh_family_review.py run \
  --source "$source_dir" --output "$fresh_dir"
```

The manifest records each original MP4 digest, model weights, reviewer implementation and run ID. Select an unused output directory for an independent rerun. Use `status --output "$fresh_dir"` to inspect the current case, `stop --output "$fresh_dir"` to stop at a case boundary, or `resume --source "$source_dir" --output "$fresh_dir"` to continue the same run. Resume verifies completed checkpoints. Each receipt records the native timeline, visual findings and uncertainties. An unassessed window means its model responses were unusable after a retry.

Score changes against the original frame-linked primary issue on each clip. The local study's independent adjudications identify the fresh formal finding and visible frames for each credited match. Report retained catches, recoveries and regressions together, and distinguish reference-unclear clips from known positives.
