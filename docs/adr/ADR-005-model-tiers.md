# ADR-005: Model tiers per task

- **Status:** Accepted · **Date:** 2026-12-01 · **Updated:** 2026-12-09

## Context
Intake uses an LLM for two jobs with different accuracy and cost needs: identifying the form and
edition of a scanned page, and extracting a flattened or scanned form into a structured schema.
Fillable forms are read from their AcroForm fields and should spend **zero** tokens.

## Decision
Tiers are configured per environment in `config/models/<env>.yaml` (`FLEETUW_ENV`); code asks
for a tier, never a model id.

| Tier | Model (on-prem) | Used for |
|---|---|---|
| `classify` | `qwen3-vl-8b-instruct` | Form identification from page-1 header/footer crops, only when the AcroForm signature and the printed footer both fail (scans) |
| `extract_vision` | `qwen3-vl-8b-instruct` | Flattened and scanned PDFs: one grayscale PNG per page (200 dpi flattened, 300 scanned) |

The model runs on Ollama through LiteLLM ([ADR-016](ADR-016-litellm-llm-provider.md)). On-prem
every tier uses the same 8B model; the tiers stay so a hosted deployment (Qwen3-VL-235B on
Bedrock, later) can give each task its own model with a config change.

- Extraction: AcroForm (fillable, 0 tokens) → page images + LLM (flattened and scanned). The
  text-layer LLM path was removed on 2026-12-09: in the local Qwen3-VL eval it read 96.7%
  against vision's 98.9%, and it swapped dates on dense driver tables. A flattened PDF's text
  layer now only confirms the VINs the model read (ADR-016).
- Fields read by each path carry a confidence from the models file (AcroForm 1.0, vision 0.8)
  in their provenance; a VIN the page does not confirm gets 0.
- Every call goes through the `LLMProvider` port, wrapped by PII redaction, metering
  (prices in `config/pricing.yaml`) and tracing decorators. Each run's cost is in its report.

## Consequences
- ✅ Model swaps are config-only, and the cost of every call is visible.
- ⚠️ Model ids and prices must be reviewed when new models ship.

## Alternatives considered
- **One model for every task.** What runs locally today; but on a hosted provider identification
  is a short classification that does not need the extraction model's price.
- **OCR + regex for scans.** Brittle across ACORD editions, and no structured provenance.
