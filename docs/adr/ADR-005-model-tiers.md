# ADR-005: Claude model tiers per task

- **Status:** Accepted · **Date:** 2026-12-01 · **Updated:** 2026-12-08

## Context
Intake uses Claude for two jobs with different accuracy and cost needs: identifying the form and
edition of a scanned page, and extracting a flattened or scanned form into a structured schema.
Fillable forms are read from their AcroForm fields and should spend **zero** tokens.

## Decision
Tiers are configured in `config/models.yaml`; code asks for a tier, never a model id.

| Tier | Model | Effort | Used for |
|---|---|---|---|
| `classify` | `claude-haiku-5-5` | low | Form identification from page-1 header/footer crops, only when the AcroForm signature and the printed footer both fail (scans) |
| `extract_text` | `claude-sonnet-5-5` | medium | Flattened PDFs: the text layer, read in order |
| `extract_vision` | `claude-sonnet-5-5` | medium | Scanned PDFs: the PDF itself as a document block |

- Extraction cascade: AcroForm (0 tokens) → text layer + Sonnet → PDF + Sonnet.
- Fields read by each path carry a confidence from `models.yaml` (AcroForm 1.0, text 0.9,
  vision 0.8) in their provenance.
- Every call goes through the `LLMProvider` port, wrapped by PII redaction, metering
  (prices in `config/pricing.yaml`) and tracing decorators. Each run's cost is in its report.

## Consequences
- ✅ Model swaps are config-only, and the cost of every call is visible.
- ⚠️ Model ids and prices must be reviewed when new models ship.

## Alternatives considered
- **One model for every task.** Simpler config, but identification is a short classification
  that does not need Sonnet's price.
- **OCR + regex for scans.** Brittle across ACORD editions, and no structured provenance.
