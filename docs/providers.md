# Assistant providers and reference inspection

The studio’s provider credentials belong to the operator of one private studio instance. Use a separate process and secret mount per workspace with a different owner. Project JSON, the browser and project exports contain no credential fields.

| Provider ID | Connection | Configuration |
| --- | --- | --- |
| `offline` | Deterministic local editor. Supports shortening, alternative openings, warm or fast staging and `Replace "old" with "new"`. | Available immediately |
| `ollama` | Local generation at `127.0.0.1:11434`. The studio checks installed weights before inference. | `STUDIO_OLLAMA_MODEL`, default `gemma3:4b` |
| `openai` | GPT via Responses | `OPENAI_API_KEY`, `STUDIO_OPENAI_MODEL`, `STUDIO_OPENAI_PRICING` |
| `anthropic` | Claude via Messages | `ANTHROPIC_API_KEY`, `STUDIO_ANTHROPIC_MODEL`, `STUDIO_ANTHROPIC_PRICING` |
| `xai` | Grok via Responses | `XAI_API_KEY`, `STUDIO_XAI_MODEL`, `STUDIO_XAI_PRICING` |
| `gemini` | Gemini via generateContent | `GEMINI_API_KEY`, `STUDIO_GEMINI_MODEL`, `STUDIO_GEMINI_PRICING` |

For each hosted provider, set the API key on the server or set its `_FILE` variable (for example, `OPENAI_API_KEY_FILE=/run/secrets/openai`). A direct key takes precedence. Use `STUDIO_ASSISTANT_PROVIDERS=offline,ollama` for a local-only studio. The default allows all listed providers to be configured. The provider catalog shows configured models and missing settings. **Test connection** queries model metadata without generating media or text. Explicitly check the model and pricing that apply to your account.

Set each `_PRICING` value to three comma-separated fields giving the **exact model ID, input USD per million tokens, and output USD per million tokens**. Use conservative rates covering the permitted request type. A missing price or model mismatch blocks paid edits. The quote covers a UTF-8 byte-based input estimate plus framing overhead and 1,500 output tokens. Requests include the selected text, direction and a bounded project context (title, format, duration, brief, script and shared series context for linked episodes). The app sends no tools. A valid quote, per-request approval and project budget reservation are required for hosted edits. The studio estimates usage at the operator’s prices. Vendor invoices remain authoritative. Uncertain charges retain their reservation.

## Local reference inspection

- Images and the first decoded frame of a video can be described by an installed Ollama vision model. Set `STUDIO_OLLAMA_VISION_MODEL` to change the default `qwen3-vl:8b-instruct`. Model files must already be installed locally. Video and audio decoding require FFmpeg.
- For speech, install the OpenAI Whisper command-line tool and set `STUDIO_WHISPER_MODEL` to an existing Whisper `.pt` weights file. Inspection runs on CPU and transcribes up to the first 60 seconds. The output names the actual scope and model. Other sound design, ambient conditions and longer passages need manual review.
- The studio keeps the original asset intact. The result is a draft description or transcript the user can review and edit.

Connector references are the [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create), [Claude Messages API](https://platform.claude.com/docs/en/build-with-claude/working-with-messages), [xAI Responses API](https://docs.x.ai/developers/rest-api-reference/inference/responses), [Gemini generateContent API](https://ai.google.dev/api/generate-content) and [Ollama chat API](https://docs.ollama.com/api/chat). Hosted wire formats are exercised using recorded-shape test fixtures.

## Studio-managed keys and additional vendors

On the studio host the Connections screen accepts, replaces and removes private keys. It never returns a saved key. Environment-managed keys are identified in the form. Remote teams can continue using centrally mounted secrets. The local terminal credential manager accepts set, test and remove for configured providers. Set reads the secret through a hidden terminal prompt. Credentials live outside the project archive in owner-only host files. Environment or mounted secrets take precedence. Make wallet/budget decisions using the price for the exact model in the customer’s contract.

A host operator can point STUDIO_ADAPTERS_FILE at a JSON array of additional OpenAI Chat Completions compatible endpoints:

~~~json
[{"id":"studio_vendor","label":"Studio vendor","base_url":"https://inference.example.com/v1","model":"approved-model-id"}]
~~~

For this example, set STUDIO_STUDIO_VENDOR_API_KEY and STUDIO_STUDIO_VENDOR_PRICING, or use the local credential manager. The connector supports model metadata, bounded chat responses, typed editorial proposals and the same project budget policy as the four built-in vendor routes. The operator controls the destination. Project files cannot redirect keys. Vendors with different protocols need a dedicated adapter.

Model-level commercial decisions use GET and POST /api/model-rights in the interactive API docs. Record the exact local model revision, source license, scope, territories and reviewer. A later restricted or withdrawn decision supersedes the previous one. Mastering checks model rights together with the selected media permissions.
