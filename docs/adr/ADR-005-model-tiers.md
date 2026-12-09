# ADR-005: Model tiers per task

- **Status:** Accepted · **Date:** 2026-12-01 · **Updated:** 2026-12-09

## Context
Intake uses an LLM for two jobs with different accuracy and cost needs: identifying the form and
edition of a scanned page, and extracting a flattened or scanned form into a structured schema.
Fillable forms are read from their AcroForm fields and should spend **zero** tokens.

## Decision
Tiers are configured in `config/models.yaml`; code asks for a tier, never a model id.

| Tier | Model (local) | Used for |
|---|---|---|
| `classify` | `qwen3-vl-8b-thinking` | Form identification from page-1 header/footer crops, only when the AcroForm signature and the printed footer both fail (scans) |
| `extract_text` | `qwen3-vl-8b-thinking` | Flattened PDFs: the text layer, read in order |
| `extract_vision` | `qwen3-vl-8b-thinking` | Scanned PDFs: the PDF itself as a document block (not yet readable by Qwen, see ADR-016) |

The model runs on Ollama through LiteLLM ([ADR-016](ADR-016-litellm-llm-provider.md)). Locally
every tier uses the same 8B model; the tiers stay so a hosted deployment (Qwen3-VL-235B on
Bedrock, later) can give each task its own model with a config change.

- Extraction cascade: AcroForm (0 tokens) → text layer + LLM → PDF + LLM.
- Fields read by each path carry a confidence from `models.yaml` (AcroForm 1.0, text 0.9,
  vision 0.8) in their provenance.
- Every call goes through the `LLMProvider` port, wrapped by PII redaction, metering
  (prices in `config/pricing.yaml`) and tracing decorators. Each run's cost is in its report.

## Consequences
- ✅ Model swaps are config-only, and the cost of every call is visible.
- ⚠️ Model ids and prices must be reviewed when new models ship.

## Alternatives considered
- **One model for every task.** What runs locally today; but on a hosted provider identification
  is a short classification that does not need the extraction model's price.
- **OCR + regex for scans.** Brittle across ACORD editions, and no structured provenance.
