# Runbook

Operating the local stack. Host ports come from `.env` (defaults shown). All data is synthetic.

In zsh (the macOS default), run `setopt interactive_comments` once before pasting commands that
end in a `# comment`.

| Console | URL |
|---|---|
| API | <http://localhost:8100/healthz> (OpenAPI at `/docs`) |
| MinIO console | <http://localhost:9001> (user/password: `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` in `.env`) |

## Bring up

`make demo` runs every step below, in order. Both can be repeated.

| Step | Does |
|---|---|
| `make up` | Creates `.env` on first run, starts MinIO, the OTel collector and the API |
| `make fetch-acord` | Licensed blanks → `.cache/acord`, sha256-checked. The only copy: never in MinIO or images (ADR-006) |

### Run intake

```bash
make inbox-drop SID=SUB-2026-0001   # render a generated package into submissions-inbox (manifest last)
```

`inbox drop` generates the submission from `config/seed/scenarios.yaml`, renders its package
from the cached blanks, and writes it to `submissions-inbox/{SID}/`. The manifest PUT fires
the MinIO → API webhook (`POST /events/minio`). The API answers 202 and runs intake in the
background. The run id is the first 12 hex characters of the manifest's sha256, so dropping
the same package again rewrites the same objects.

Fillable packages (`SUB-2026-0001`, …) never call the LLM. Flattened (`SUB-2026-0002`) and
scanned (`SUB-2026-0008`) ones call the live LLM and need Ollama running with the model pulled
(below). A scanned package takes minutes on a laptop.

### Data layout (MinIO)

Three buckets, created by `minio-init` from `src/fleetuw/config/infra.py`:

| Bucket / prefix | Written by | Contents |
|---|---|---|
| `submissions-inbox/{SID}/` | `inbox drop` | The package intake reads: ACORDs, driver schedule (xlsx), loss runs, email (eml), `manifest.json` (its PUT triggers the webhook) |
| `artifacts/extraction/{SID}/{run_id}.json` | intake | The `SubmissionExtract`, with per-field provenance |
| `artifacts/extraction/{SID}/{run_id}.report.json` | intake | Per-document identification, path, errors, DQ details, conflicts, rejected values, cost |
| `telemetry/otel/year=…/…/minute=…/` | OTel collector | `logs_*.json` and `traces_*.json` (OTLP JSON) |

### Useful options

```bash
make acord-inventory                # regenerate contracts/acord/*_fields.json from the cached blanks
```

## Logs and traces

The API exports its `fleetuw.*` logs and its spans over OTLP to the collector, which writes them
to the MinIO `telemetry` bucket every few seconds (`infra/otel-collector.yaml`, `awss3` exporter).
There is no viewer: read the JSON files in the MinIO console or with `mc`. Each log record carries
the `traceId`/`spanId` of the span it was written in. An intake run is one `intake` span with an
`extraction.document` child per PDF and a `chat <model>` span per LLM call (metadata only:
no prompts, completions or extracted values). The same logs also go to `docker compose logs api`.

## Extraction and the LLM

Intake reads each PDF the cheapest way that works: AcroForm fields (fillable, 0 tokens) →
text layer + LLM (flattened) → the PDF itself + LLM (scanned; not yet readable by Qwen,
see below). Scans are identified by the
LLM from page-1 header/footer crops. Calls go through LiteLLM to the model each tier names in
`config/models.yaml` (ADR-016). Adapters are chosen by `ADAPTERS_PROFILE`:

| Profile | Object store | LLM |
|---|---|---|
| `test` (unit tests) | in memory | none bound; tests inject a scripted fake |
| `local` (compose default, the eval) | MinIO | live: Qwen3-VL-8B-Thinking on the host's Ollama |

### Local LLM (Ollama)

Ollama runs on your Mac, outside Docker, so it can use the GPU. Once:

```bash
brew install ollama
ollama serve                       # or start the Ollama app
ollama pull qwen3-vl:8b-thinking   # about 6.2 GB
```

With `LLM_API_BASE` blank in `.env`, compose reaches Ollama at
`http://host.docker.internal:11434` and the eval (on the host) at `http://localhost:11434`. Set
it only for an Ollama elsewhere. `LLM_API_KEY` stays empty for Ollama. Keep comments off `.env`
lines: make reads `.env` too.

Each tier's `context_window` is sent to Ollama as `num_ctx` (keep it the same for tiers that
share a model, or Ollama reloads the model between them): without it Ollama loads the model
with 4096 tokens of context and silently cuts a multi-page prompt. The model reasons before
answering, and the reasoning spends `max_tokens`; if a tier runs out, the call returns no
answer (`stop_reason` `max_tokens` in the log) and intake escalates or flags the document.

**Scanned PDFs are not read yet.** The vision path sends the PDF as a `document` block, and
Qwen3-VL on Ollama reads only images, so the adapter rejects it: the document fails with
`LlmRequestError: unsupported content block 'document'` in its report, and the rest of the
submission is still processed. The same applies when a flattened PDF's text read escalates to
vision. Turning scans into images is separate work.

### Evaluate

```bash
make extraction-eval       # the live LLM on the eval set → docs/extraction-accuracy.md; exit 1 below a threshold
uv run fleetuw extraction eval --case SUB-2026-0008:scanned --max-usd 1   # one case
```

The eval needs the cached blanks (`make fetch-acord`) and Ollama with the model pulled. It stops before
the next call once the spend reaches `MAX_EVAL_USD` (default $5). The local model is priced at
$0, so the cap matters only for a hosted model. Thresholds: fillable 100%, flattened ≥ 98%, scanned ≥ 95%, and VIN / date of birth /
licence number exact. Run it by hand after changing a prompt, a field map or `models.yaml`: it is
the only accuracy check, since no LLM responses are recorded and nothing runs it automatically.

**Prompts** are Markdown files in `config/prompts/`, named after the model tiers in
`config/models.yaml`. `{placeholders}` are filled in by the code. `*.user.md` files are the
instruction sent with the document. The dev override hot-reloads the API's source; after a prompt
edit, `docker compose restart api`, then rerun the eval.

## Troubleshooting

| Symptom | Fix |
|---|---|
| API `unhealthy`, logs show `ModuleNotFoundError` | Images are stale after a dependency change: `make build && make up` |
| `fetch-acord`: sha256 mismatch | The upstream file changed. Do not use it: confirm the new edition, update `config/acord/sources.yaml` and run `fleetuw acord inventory --check` |
| `inbox drop`: "blank missing or corrupt" | Run `make fetch-acord` (blanks come only from `.cache/acord`) |
| `BudgetExceededError` during the eval | `MAX_EVAL_USD` reached. Raise the cap or run fewer `--case`s |
| `intake … failed` with `LlmUnavailableError: LLM connection failed` in the API log | Ollama is not running or not reachable: `ollama serve`, check `curl localhost:11434/api/tags`, then clear `submissions-inbox/{SID}/` and drop again |
| `LlmRequestError: LLM returned 404` in the API log | The model is not pulled: `ollama pull qwen3-vl:8b-thinking` |
| Extraction `stop_reason=max_tokens` warnings, documents flagged `DQ_LOW_CONFIDENCE` | The model ran out of tokens while reasoning: raise the tier's `max_tokens` (and `context_window`) in `config/models.yaml` |
| Inbox drop starts nothing | The package bytes are unchanged, so no PUT event fired. Delete `submissions-inbox/{SID}/` in the MinIO console and drop again; check `docker compose logs api` for `POST /events/minio` |
| `intake {SID}/{run_id} failed` in the API log | The traceback follows in the same log (and in `telemetry/`); the report, if written, is at `artifacts/extraction/{SID}/{run_id}.report.json` |
| An API restart while intake was running | Nothing to do: at start the API reruns every inbox manifest that has no report yet (`resuming intake {SID}/{run_id}` in the log) |
| Intake fails with `FileNotFoundError: contracts/acord/…` | A stale image: `make build && make up` |
| Intake `DQ_UNKNOWN_FORM_EDITION` | The PDF names an ACORD edition not in `config/acord/forms.yaml` (see the report's `documents[].identification`) |
| Nothing in the `telemetry` bucket | The collector is down or misconfigured: `docker compose logs otel-collector` (a config error exits at start). A config change needs `docker compose restart otel-collector` |

## Reset

```bash
make down      # stop, keep volumes
make clean     # stop and delete all volumes (MinIO); then `make demo`
```
