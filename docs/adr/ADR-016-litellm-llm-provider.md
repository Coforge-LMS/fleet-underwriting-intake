# ADR-016: LLM calls through LiteLLM; Qwen3-VL on local Ollama

- **Status:** Accepted · **Date:** 2026-12-09

## Context
Intake's models are **Qwen3-VL**: `Qwen3-VL-8B-Thinking` on each developer's Mac through
Ollama now, and `Qwen3-VL-235B-A22B-Instruct` on Amazon Bedrock later. The two run on
different providers with different APIs, so provider choice must stay out of the code.
Compared with the hosted model used before, Qwen3-VL through Ollama reads **images, not PDFs**,
has **no prompt caching** and **no effort setting**, and the Thinking variant **reasons before
it answers**, inside the same output budget.

## Decision
1. **One adapter, `LiteLLM`** (`adapters/llm/litellm_llm.py`), calls `litellm.acompletion`
   in-process. No proxy service. `litellm` and `openai` (whose exceptions LiteLLM raises; a
   declared dependency) are imported only by adapters (import-linter, ADR-015).
2. **Routing is config.** In `config/models.yaml` each tier names a `model` (the pricing key)
   and a `deployment`, the LiteLLM model string: `ollama_chat/qwen3-vl:8b-thinking` today,
   a `bedrock/…` string later. Settings: `LLM_API_BASE`, `LLM_API_KEY` (unused by Ollama),
   `LLM_TIMEOUT_S`.
3. **Provider-neutral content.** Callers send `text` and base64 `image` blocks; the adapter
   translates them to the OpenAI chat format. A `document` (PDF) block is a `LlmRequestError`:
   Qwen3-VL reads images only. The vision extractor still sends the PDF, so scanned documents
   (and flattened ones whose text read escalates to vision) fail per document until scans are
   sent as images; that conversion is separate work, outside this adapter.
4. **Structured outputs** use `response_format` with a strict JSON schema (refs inlined,
   every object closed and fully required; Ollama applies it as constrained decoding), then
   explicit pydantic validation. A refusal, truncation or schema mismatch is `value=None`
   with usage kept, so it is still metered. Answer models come from the ACORD field maps
   (`documents/llm_schema.py`): every property required, `""` for blank, no unions or nulls.
5. **Thinking.** LiteLLM returns the reasoning apart from the answer; a `<think>` block left
   in the content is stripped. Reasoning spends `max_tokens`: running out mid-reasoning leaves
   no answer (`stop_reason="max_tokens"`), so tiers get at least 4096 output tokens. There is
   no effort setting and no prompt caching, so the port carries neither.
6. **Tier and context.** Each request names its tier, which picks the deployment and the
   `context_window`, sent to Ollama as `num_ctx`. Ollama loads a model with 4096 tokens of
   context unless told and reloads it whenever the size changes, so tiers sharing a model keep
   one size (32768). One page image is about 2100 tokens at 150 dpi.
7. **Errors and retries.** LiteLLM does not retry (`num_retries=0`). Connection errors,
   timeouts, 408/409/429 and 5xx are `LlmUnavailableError` (retry); other errors, such as a
   model not pulled (404) or a mistyped provider prefix, are `LlmRequestError`.
8. **Pricing stays ours** (`config/pricing.yaml`, keyed by `model`). The local model is priced
   at 0 and still metered (tokens, latency). LiteLLM's cost tracking is not used.
9. **PII.** `PiiRedactingLLM` masks labelled dates of birth, licence numbers and SSNs in text
   blocks, except for forms whose field map reads them. Images are never altered;
   identification sends header/footer crops only.
10. **No recorded responses.** Unit tests inject a fake `acompletion` or a scripted
    `LLMProvider` (the `test` profile binds no LLM). Accuracy is measured by the live
    `fleetuw extraction eval`, behind `BudgetLLM` (`MAX_EVAL_USD`).

## Consequences
- ✅ Swapping model or provider (Ollama → Bedrock) is a `models.yaml` and `pricing.yaml`
  change plus credentials; no adapter code.
- ✅ Local runs cost nothing and send no data off the machine.
- ⚠️ The 8B model is slower and less accurate than a large hosted model, most of all on scans.
  The eval thresholds are unchanged, so `make extraction-eval` may fail on it; that is
  accepted for local development.
- ⚠️ Scanned PDFs cannot be read until they are sent as images (decision 3).
- ⚠️ A call with several images can take minutes on a laptop (`LLM_TIMEOUT_S`, default 600 s).
- ⚠️ LiteLLM releases often; it is pinned to one minor version.

## Alternatives considered
- **A LiteLLM proxy service.** One more container to run, for no gain with one caller.
- **A hand-written OpenAI-compatible client on httpx.** Covers Ollama, but Bedrock would need
  a second adapter.
- **Rendering PDFs to images inside the adapter.** Keeps the adapter to transport only;
  how scans become images belongs to the document reading code.
