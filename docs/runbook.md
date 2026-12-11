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
| `artifacts/extraction/{SID}/{run_id}.report.json` | intake | Per-document identification, path, errors, DQ details, conflicts, rejected values, driver schedule errors, cost. Written last: a run with a report is done |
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

Intake reads each PDF the cheapest way that works: AcroForm fields (fillable, 0 tokens), or
one grayscale image per page + LLM (flattened at 200 dpi, scanned at 300). Scans are identified by the
LLM from page-1 header/footer crops. Calls go through LiteLLM to the model each tier names in
`config/models/<env>.yaml` (ADR-016). `FLEETUW_ENV` names the environment and picks the
adapters and that file:

| Environment | Object store | LLM |
|---|---|---|
| `onprem` (compose default, the eval) | MinIO | live: Qwen3-VL-8B-Instruct on the host's Ollama |
| `aws` (Fargate worker, [AWS](#aws)) | S3 | live: Qwen3-VL-235B-A22B on Amazon Bedrock |
| `ADAPTERS_PROFILE=test` (unit tests) | in memory | none bound; tests inject a scripted fake |

**VINs are checked, not trusted.** A VIN the model read must appear in a flattened PDF's text
layer, or, on a scan, be a valid VIN (17 characters, correct check digit). One that is not gets
confidence 0: the report says `vehicles[N].vin …: not confirmed by the page; needs review`, and
intake raises `DQ_LOW_CONFIDENCE` (not `DQ_INVALID_VIN`: a misread looks like a broker's typo),
so the submission is referred to a person. There is no hosted fallback.

### Local LLM (Ollama)

Ollama runs on your Mac, outside Docker, so it can use the GPU. Once:

```bash
brew install ollama
ollama serve                       # or start the Ollama app
ollama pull qwen3-vl:8b-instruct   # about 6.2 GB; not qwen3-vl:8b, the Thinking build
```

With `LLM_API_BASE` blank in `.env`, compose reaches Ollama at
`http://host.docker.internal:11434` and the eval (on the host) at `http://localhost:11434`. Set
it only for an Ollama elsewhere. `LLM_API_KEY` stays empty for Ollama. Keep comments off `.env`
lines: make reads `.env` too.

Each tier's `context_window` is sent to Ollama as `num_ctx` (keep it the same for tiers that
share a model, or Ollama reloads the model between them): without it Ollama loads the model
with 4096 tokens of context and silently cuts a multi-page prompt. A page image costs about
4000 tokens; a PDF with more pages than fit beside `max_tokens` fails its read ("do not fit
the … context") instead of being cut, and is flagged.

Ollama answers one request at a time, so `max_concurrency: 1` in the models file queues calls
in the app; `LLM_TIMEOUT_S` counts only from the moment a call starts. On an Apple M5 (24 GB) a
page takes 30–60 s and a typical package (125, 127, three 129s, a 163) about 9–11 minutes; the
model needs about 12 GB with the 49152-token context.

### Evaluate

```bash
make extraction-eval       # the live LLM on the eval set → docs/extraction-accuracy.md; exit 1 below a threshold
uv run fleetuw extraction eval --case SUB-2026-0008:scanned --max-usd 1   # one case
```

The eval needs the cached blanks (`make fetch-acord`) and Ollama with the model pulled. It stops before
the next call once the spend reaches `MAX_EVAL_USD` (default $5). The local model is priced at
$0, so the cap matters only for a hosted model. Thresholds: fillable 100%, flattened ≥ 98%, scanned ≥ 95%, and VIN / date of birth /
licence number exact. Run it by hand after changing a prompt, a field map or the models file: it is
the only accuracy check, since no LLM responses are recorded and nothing runs it automatically.
On-prem it takes about an hour. Expect scanned ≥ 95% and flattened about 99%, with the
occasional VIN misread failing the key-field gate; each such VIN is flagged for review in
intake (see above).

**Prompts** are Markdown files in `config/prompts/`, named after the model tiers in
the models file. `{placeholders}` are filled in by the code; `extract.user.md` carries the
answer's JSON schema (`{schema}`), which constrained decoding alone never shows the model.
`*.user.md` files are the instruction sent with the document. The dev override hot-reloads the API's source; after a prompt
edit, `docker compose restart api`, then rerun the eval.

## AWS

`FLEETUW_ENV=aws` runs the same agent against S3 and Qwen3-VL-235B on Bedrock
(`config/models/aws.yaml`). Intake is started by the inbox bucket, not a webhook: each
`manifest.json` PUT sends an S3 event to an SQS queue, and `fleetuw intake worker` (a Fargate
task in a private subnet) runs intake for it ([ADR-017](adr/ADR-017-s3-sqs-intake-trigger.md)).
To create, run and delete the whole pipeline, see the [AWS runbook](aws-runbook.md)
(a CloudFormation stack, `infra/aws/fleetuw.yaml`).

| Variable | Example | Notes |
|---|---|---|
| `FLEETUW_ENV` | `aws` | S3, SQS and Bedrock adapters |
| `AWS_REGION` | `us-east-1` | buckets, queue and Bedrock; ECS sets it in every task |
| `S3_BUCKET_PREFIX` | `nk-fleetuw-` | real buckets are `<prefix>submissions-inbox`, `<prefix>artifacts` |
| `INTAKE_QUEUE_URL` | `https://sqs.us-east-1.amazonaws.com/<account>/fleetuw-intake` | the worker only |

No credentials are configured: boto3 uses the ECS task role on Fargate, and your AWS CLI login
on a laptop. Leave `OTEL_EXPORTER_OTLP_ENDPOINT` unset; logs go to CloudWatch through the task
definition's `awslogs` driver.

### Check from a laptop first

With your own credentials and no VPC, this tests S3 and Bedrock (including structured output)
before any networking:

```bash
export FLEETUW_ENV=aws AWS_REGION=us-east-1 S3_BUCKET_PREFIX=<prefix>
uv run fleetuw inbox drop SUB-2026-0002   # renders the package into S3 (blanks stay local)
uv run fleetuw intake run SUB-2026-0002   # exit 0 done, 1 intake failed, 2 manifest missing, 3 crash
aws s3 ls s3://<prefix>artifacts/extraction/SUB-2026-0002/
```

Then with the queue and the bucket notification set up:

```bash
export INTAKE_QUEUE_URL=https://sqs.us-east-1.amazonaws.com/<account>/fleetuw-intake
uv run fleetuw inbox drop SUB-2026-0008
uv run fleetuw intake worker --drain      # exits once the queue is empty
```

### What the worker does with a message

| Message | Outcome | Afterwards |
|---|---|---|
| `s3:TestEvent`, or no inbox manifest key | skipped | deleted |
| not an S3 event; manifest missing or invalid | rejected | deleted |
| the run's report already exists | duplicate | deleted |
| intake finished | done | deleted |
| `IntakeFailedError` (no usable extract) | failed | deleted; the report says why |
| any other error, reading the manifest included | retry | redelivered after the visibility timeout; dead-lettered after 3 |

While intake runs, the worker extends the message's visibility by 900 s every 450 s, so a long
run is not handed to a second worker. On stop, ECS sends SIGTERM: the worker finishes the
current message, but ECS kills the task after its stop timeout (default 30 s, at most 120 s),
and a run cut short is redelivered later. An idle worker may take up to 20 s (its long poll)
to notice the stop.

A message in `fleetuw-intake-dlq` failed three times: read the worker's log in CloudWatch for
its message id, fix the cause, then redrive it from the SQS console.

The task role needs `s3:GetObject` and `s3:ListBucket` on the inbox (without ListBucket a
missing manifest reads as 403, not 404), `s3:PutObject` and `s3:GetObject` on
`artifacts/extraction/*`, `s3:ListBucket` on the whole artifacts bucket, not limited to a
prefix (without it S3 answers a HEAD on a missing report with 403, and the duplicate check fails),
`bedrock:InvokeModel` on the Qwen model, and `sqs:ReceiveMessage`, `sqs:DeleteMessage`,
`sqs:ChangeMessageVisibility` on the queue.

## Troubleshooting

| Symptom | Fix |
|---|---|
| API `unhealthy`, logs show `ModuleNotFoundError` | Images are stale after a dependency change: `make build && make up` |
| `fetch-acord`: sha256 mismatch | The upstream file changed. Do not use it: confirm the new edition, update `config/acord/sources.yaml` and run `fleetuw acord inventory --check` |
| `inbox drop`: "blank missing or corrupt" | Run `make fetch-acord` (blanks come only from `.cache/acord`) |
| `BudgetExceededError` during the eval | `MAX_EVAL_USD` reached. Raise the cap or run fewer `--case`s |
| `intake … failed` with `LlmUnavailableError: LLM connection failed` in the API log | Ollama is not running or not reachable: `ollama serve`, check `curl localhost:11434/api/tags`, then `docker compose restart api` (startup reruns every run that has no report) |
| `LlmRequestError: LLM returned 404` in the API log | The model is not pulled: `ollama pull qwen3-vl:8b-instruct` |
| Extraction `stop_reason=max_tokens` warnings, documents flagged `DQ_LOW_CONFIDENCE` | The answer ran past the tier's `max_tokens`: raise it (and `context_window`) in `config/models/onprem.yaml` |
| `LlmUnavailableError: LLM connection failed … timed out` | A call ran longer than `LLM_TIMEOUT_S` once started: raise it, or check `ollama ps` for a model running on the CPU |
| Settings fail at start: `env … Input should be 'onprem'` | `.env` still has `FLEETUW_ENV=local` (or `ADAPTERS_PROFILE=local`): set `FLEETUW_ENV=onprem` and delete `ADAPTERS_PROFILE` |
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
