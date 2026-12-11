# Fleet Underwriting: Intake Agent

The intake agent for commercial fleet auto submissions. A broker package lands in MinIO. Intake
identifies each ACORD form, extracts it the cheapest way that works (AcroForm fields, or page
images plus an LLM), and writes a `SubmissionExtract` and a report back
to MinIO. Everything runs in Docker Compose.

```
submissions-inbox/{SID}/manifest.json ──PUT──▶ MinIO webhook ──▶ API POST /events/minio
                                                                  │ (202, runs in background)
                                                                  ▼
                                                               intake ──▶ artifacts/extraction/{SID}/{run_id}.json
                                                                  │                              {run_id}.report.json
                                                     OTLP logs + traces
                                                                  ▼
                                                     OTel collector ──awss3──▶ telemetry/otel/…
```

## Quick start

You need Docker (with Compose v2), make and internet access.

```bash
make demo                            # .env, MinIO + collector + API, ACORD blanks
make inbox-drop SID=SUB-2026-0001    # render a package into the inbox: intake runs
```

`SUB-2026-0001` is fillable, so intake needs no LLM. Flattened and scanned packages
(`SUB-2026-0002`, `SUB-2026-0008`, …) call Qwen3-VL on your Mac's Ollama: install it and pull
the model first ([runbook](docs/runbook.md#local-llm-ollama)).

The extract and its report appear under `artifacts/extraction/SUB-2026-0001/` in the MinIO console
(<http://localhost:9001>). Logs and traces appear under `telemetry/otel/` within a few seconds.
The API is at <http://localhost:8100/docs>. Details are in the [runbook](docs/runbook.md).

ACORD forms are licensed and kept only in `.cache/acord/`, never in MinIO or images ([ADR-006](docs/adr/ADR-006-acord-licensing-storage.md)).
`make demo` downloads them from the URLs in `config/acord/sources.yaml` and checks each file. If
that site is down, copy `.cache/acord/` from a machine that has it.

## Development

Also needs [uv](https://docs.astral.sh/uv/) and python3.

```bash
make install
make test
make help
```

| To change | Edit |
|---|---|
| The agent | `src/fleetuw/agents/intake.py` |
| What intake tells the LLM | `config/prompts/*.md`, then `make extraction-eval` ([runbook](docs/runbook.md#evaluate)) |
| Which model each step uses | `config/models/<env>.yaml` (LiteLLM model strings; `FLEETUW_ENV`) |
| Which adapter backs a port | `src/fleetuw/config/wiring.py` |
| The AWS resources (create, run, delete) | `infra/aws/fleetuw.yaml` (CloudFormation), `infra/aws/fleetuw-aws.sh` ([AWS runbook](docs/aws-runbook.md)) |
| How intake runs on AWS (S3, SQS, Bedrock) | `src/fleetuw/worker.py`, `config/models/aws.yaml` ([runbook](docs/runbook.md#aws)) |
| ACORD editions and field maps | `config/acord/` |
