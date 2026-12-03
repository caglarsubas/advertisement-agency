# Advertisement Agency Studio

A self-hostable production workspace for writing, storyboarding, voicing, editing and delivering ads and narrative films. Projects retain their source media, selected takes, screenplays, edit history, language variants and review decisions independently of the model that generated them.

## Run the studio

Install Python 3.11–3.13, uv, Node.js 22 or later, npm, FFmpeg and FFprobe. From the checkout, run:

~~~sh
./scripts/start
~~~

Open [the local studio](http://127.0.0.1:8000). The interactive API reference is at [the API docs](http://127.0.0.1:8000/docs). Set STUDIO_PORT to choose a different port. The default installation uses SQLite under data/ and a local content-addressed media library. All editor fonts and application assets are served locally.

1. Create a 10–60 second advertisement. **Forma bottle** starts a product shoot. **Neighborhood café** follows a customer from a wet Istanbul street to her first espresso. Its five editable shots scale to your runtime and include character, location, framing and location-sound directions. Choose English, Turkish or both for the screenplay. Supply moving takes and recordings during production. The API accepts `"template": "cafe"` on `POST /api/projects`. A blank brief is available for every format, including short episodes of 1–5 minutes, series episodes of 10–45 minutes and films of 45–120 minutes.
2. In **Script**, draft an original screenplay and timed coverage with a connected local or hosted writing model, compare the proposal, then accept or dismiss it. Expand individual beats into coverage as the project grows. Approved earlier versions remain accessible in revision history.
3. Import reference documents, photos, footage, dialogue, music and effects under **Ingredients**. Record usage rights and link references to characters, products and locations. Text, PDF and DOCX can be extracted directly. Local vision and transcription can inspect media when their models are configured.
4. Build the storyboard, select or generate takes, record per-shot direction and Turkish/English voiceover, and choose framing for each aspect ratio. A preview can use illustrated boards and synthesized guide narration. A master requires selected media, cleared narration where scripted, current rights and recorded approvals.
5. Review the cut in **Delivery**. Create a revocable invitation pinned to a revision or finished render. Export a channel cut, captions, audio stems and technical manifest, or download the portable editorial ZIP. Restore a ZIP to a new project and reopen the original media without its production provider.

For connected productions, keep shared characters, locations and continuity in a series collection. Assign sequences, lock approved sections and preserve alternate cuts. Cost and qualification records distinguish render capacity, creative acceptance and buyer decisions. See [long-form production](docs/long-form.md).

For motion defects, open **Review and repair video** on the saved storyboard shot. The worker can generate the first take or start from an existing clip, locate suspect frames, and test up to ten repairs against the baseline. Each run exposes the best measured take and its frame-level evidence. [Repair workflow and stop conditions](docs/media-workers.md#review-and-repair-a-video-take)

## AI connections

The studio runs its core editorial, preview, review and export pipeline offline. An installed Ollama model provides local writing. Separate local workers supply optional generative image, motion and voice capabilities. The Connections panel shows available assistant routes. Local generation reports missing checkpoints or runtimes before a job starts.

OpenAI/GPT, Anthropic/Claude, xAI/Grok and Google/Gemini have built-in assistant adapters. The customer controls its credentials on the studio host. On the studio host, open **Connections → Manage studio key** to set a key, model and input/output token prices. Mounted secrets, environment variables and the terminal credential manager are also supported. For example, substituting the chosen model and current contract prices:

~~~sh
uv run python -m studio.credentials set openai --model MODEL_ID --input-rate INPUT_USD_PER_MILLION --output-rate OUTPUT_USD_PER_MILLION
uv run python -m studio.credentials test openai
uv run python -m studio.credentials remove openai
~~~

The set command reads the key through a hidden prompt and atomically replaces its private file. A project’s hosted budget starts at zero. The producer reviews the maximum estimated charge before authorizing each hosted request. Console-managed keys can also be revoked at their issuer. See [provider setup and custom adapters](docs/providers.md) and [local media worker setup](docs/media-workers.md).

## Deployment and verification

For PostgreSQL and a containerized studio, set STUDIO_ACCESS_TOKEN and a random URL-safe STUDIO_DB_PASSWORD in the deployment environment. Run:

~~~sh
docker compose up --build
~~~

Open [the containerized studio](http://127.0.0.1:8310). Use a TLS reverse proxy for network access. The access token is the staff credential for one studio. A review link grants access to its specific revision and selected video. Keep credential files, underlying databases and media volumes inside the studio trust boundary.

The API and worker can run separately. Install infrastructure extras with the command below, set STUDIO_WORKER=external on the API, then run either the database worker or the Temporal worker. Worker and API processes must share the database and media store.

~~~sh
uv sync --locked --extra infrastructure --extra test
uv run --no-sync python -m studio.jobs
# For an existing Temporal server, run this worker instead:
uv run --no-sync python -m studio.temporal_worker
~~~

| Setting | Purpose |
|---|---|
| STUDIO_DATA_DIR | Database fallback, local media cache and studio-owned credential directory. Default is data/. |
| STUDIO_DATABASE_URL | PostgreSQL SQLAlchemy URL using the psycopg driver, or a SQLite URL. |
| STUDIO_S3_BUCKET and STUDIO_S3_ENDPOINT | Store originals and outputs in an existing S3-compatible bucket. The worker resolves hash-addressed objects to a local cache. Configure credentials using the SDK’s credential chain. |
| STUDIO_TEMPORAL_ADDRESS and STUDIO_TEMPORAL_QUEUE | Temporal endpoint and queue, default localhost:7233 and studio-production. |
| STUDIO_ACCESS_TOKEN | Staff sign-in and bearer credential for network hosting. Without it the studio accepts loopback staff connections only. |
| STUDIO_CREDENTIAL_DIR and STUDIO_ADAPTERS_FILE | Optional per-studio private credential directory and administrator-installed compatible provider definitions. |

Run the regression suite, frontend build and optional runtime qualification:

~~~sh
uv sync --locked --extra test --extra infrastructure
.venv/bin/pytest -q
npm --prefix frontend ci
npm --prefix frontend run build
.venv/bin/python scripts/qualify_duration.py 10 60 300 2700 7200
~~~

The last command actually encodes each synthetic timeline, checks frame count and duration with FFprobe, and removes the large temporary masters and stems. Reserve disk space for full-length PCM tracks. [Production roadmap and release criteria](docs/ROADMAP.md)

## Recover a studio

A project ZIP is an editorial handoff for one cut. For whole-studio recovery, run the following commands on the operator host. The backup includes all project revisions, named cuts, series canon, decisions, rights records, job outputs, budget entries and the referenced original media. Store this file as confidential production material.

~~~sh
uv run python -m studio.backup create /secure/backups/studio-recovery.zip
STUDIO_DATA_DIR=/path/to/new-studio uv run python -m studio.backup restore /secure/backups/studio-recovery.zip
~~~

Point the restore process at an empty database and the intended object store. In PostgreSQL deployments set STUDIO_DATABASE_URL for the recovery database as well. Restore verifies checksums and restores the database in one transaction. It preserves reviewer decisions and revokes open invitations. Restore operator credentials and the signing certificate separately through the studio’s secret manager.

## Editorial round trip

Export the editable ZIP and preserve studio clip metadata and relative media references in the editor. An edited OTIO Picture track can be imported in **Timeline**. The studio conforms cuts, repeated shots, source in points and the adjacent hold frames it generated. Timeline import checks total runtime and saves a new revision. Mix changes and unsupported transitions/effects can be flattened to new takes before import.

## Reproduce the bilingual sample

With the local image and speech models provisioned, the sample producer creates a fresh, fictional Forma project, generates four reference-linked widescreen stills, a portrait pack shot and eight spoken lines, assigns the takes and renders English and Turkish widescreen and vertical previews. Add `--motion` to generate four video takes with the local Wan worker. Each run creates a separate project and prints its identifier and download links.

~~~sh
.venv/bin/python scripts/produce_sample_ad.py --url http://127.0.0.1:8000 --motion
~~~

See the [observed qualification results and remaining production decisions](docs/validation/2026-12-02.md).
