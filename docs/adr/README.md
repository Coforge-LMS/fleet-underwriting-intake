# Architecture Decision Records

Short [MADR](https://adr.github.io/madr/)-style records. Each one describes a decision that is
in force today: when a decision changes, update its ADR; when it no longer applies, delete it.
Numbers are never reused, so gaps are deleted records.

| ADR | Title |
|---|---|
| [004](ADR-004-minio-object-store.md) | MinIO as the S3-compatible object store |
| [005](ADR-005-model-tiers.md) | Model tiers per task |
| [006](ADR-006-acord-licensing-storage.md) | ACORD form licensing and storage |
| [007](ADR-007-pymupdf.md) | PyMuPDF for ACORD form filling and PDF rendering |
| [015](ADR-015-modular-backend.md) | Enforced layers and by-name injection |
| [016](ADR-016-litellm-llm-provider.md) | LLM calls through LiteLLM; Qwen3-VL on Ollama (on-prem) and Bedrock (AWS) |
| [017](ADR-017-s3-sqs-intake-trigger.md) | On AWS, the inbox bucket starts intake through SQS |
