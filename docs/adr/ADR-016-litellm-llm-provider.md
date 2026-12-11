# ADR-016: LLM calls through LiteLLM; Qwen3-VL on Ollama (on-prem) and Bedrock (AWS)

- **Status:** Accepted · **Date:** 2026-12-09 · **Updated:** 2026-12-10 (`aws` environment:
  `config/models/aws.yaml`, Bedrock region)

## Context
Intake's models are **Qwen3-VL**: `Qwen3-VL-8B-Instruct` on Ollama on-prem, and
`Qwen3-VL-235B-A22B` on Amazon Bedrock on AWS (`qwen.qwen3-vl-235b-a22b`, on demand in
us-east-1 and us-west-2). One codebase serves both, so provider choice must stay out of the
code. Compared with the hosted model used before, Qwen3-VL **reads images, not PDFs**, and has
**no prompt caching** and **no effort setting**.

The choices below follow a local eval of Qwen3-VL-8B on the same documents the hosted model
was scored on (2026-12-09, Apple M5 24 GB, Ollama 0.40.19, Q4_K_M): scanned 100% on the test
set and 99.2% held out; flattened 98.9% through page images against 96.7% at best through the
text layer. There is **no hosted fallback**: what the local model cannot be trusted on goes to
a person.

## Decision
1. **One adapter, `LiteLLM`** (`adapters/llm/litellm_llm.py`), calls `litellm.acompletion`
   in-process. No proxy service. `litellm` and `openai` (whose exceptions LiteLLM raises; a
   declared dependency) are imported only by adapters (import-linter, ADR-015).
2. **The environment is config.** `FLEETUW_ENV` (`onprem`; `aws` with its adapters) picks the
   adapters in `wiring.py` and the models file `config/models/<env>.yaml`. In it each tier
   names a `model` (the pricing key) and a `deployment`, the LiteLLM model string:
   `ollama_chat/qwen3-vl:8b-instruct` on-prem, a `bedrock/…` string on AWS. Settings:
   `LLM_API_BASE`, `LLM_API_KEY` (unused by Ollama), `LLM_TIMEOUT_S`.
3. **The Instruct build, at temperature 0.** The Thinking build (`qwen3-vl:8b`) ignores
   `think: false`; on one page it reasoned for 11 minutes and returned nothing. Qwen3-VL's
   default temperature is 1; each tier sets `temperature: 0`, which made reruns byte-identical.
4. **Page images, rendered in the document code.** Callers send `text` and base64 `image`
   blocks; the adapter translates them to the OpenAI chat format and rejects a `document`
   (PDF) block. `documents/identify.page_pngs` renders each page as a **grayscale PNG at the dpi
   each variant was measured at**: scans at 300 (about 4300 tokens), which read hard VINs that
   200 dropped a character from; flattened at 200 (98.9%), since at 300 the model shifted the
   ACORD 125 mailing address by one field. 150 dpi misread digits in amounts. **Flattened PDFs are read from images too** (the text-layer LLM
   path is gone, ADR-005).
5. **Structured outputs, with the schema in the prompt.** `response_format` carries a strict
   JSON schema (refs inlined, every object closed and fully required), which Ollama applies as
   constrained decoding, then pydantic validates the answer. Constrained decoding never shows
   the model the schema's field descriptions, so `extract.user.md` also carries the schema
   (`{schema}`): worth +9 points on a scanned page in the eval. A refusal, truncation or schema
   mismatch is `value=None` with usage kept, so it is still metered.
6. **VINs are checked, not trusted.** Every VIN misread in the eval dropped or added a
   character, and every one failed the check below. `documents/extraction.unverified_vins`: on
   a flattened PDF the VIN must appear in the text layer as a whole token; on a scan it must be
   17 characters with a correct check digit. An unconfirmed VIN gets provenance confidence 0
   and an error in the report, so intake raises `DQ_LOW_CONFIDENCE` and the submission goes to
   a person. It does **not** raise `DQ_INVALID_VIN`: a misread looks exactly like a broker's
   typo. A VIN the text layer confirms but whose check digit is wrong is still invalid.
7. **Tier, context and concurrency.** Each request names its tier, which picks the
   deployment, temperature and `context_window`, sent to Ollama as `num_ctx`. Ollama loads a
   model with 4096 tokens of context unless told and reloads it whenever the size changes, so
   tiers sharing a model keep one size (49152; about 12 GB). A PDF with more pages than fit
   beside `max_tokens` fails its read instead of being silently cut. Ollama answers one request
   at a time, so `max_concurrency: 1` queues calls in the adapter: the timeout counts only from
   the moment a call starts.
8. **Errors and retries.** LiteLLM does not retry (`num_retries=0`). Connection errors,
   timeouts, 408/409/429 and 5xx are `LlmUnavailableError` (retry); other errors, such as a
   model not pulled (404) or a mistyped provider prefix, are `LlmRequestError`.
9. **Pricing stays ours** (`config/pricing.yaml`, keyed by `model`). The local model is priced
   at 0 and still metered (tokens, latency). LiteLLM's cost tracking is not used.
10. **PII.** `PiiRedactingLLM` masks labelled dates of birth, licence numbers and SSNs in text
    blocks, except for forms whose field map reads them. Images are never altered;
    identification sends header/footer crops only.
11. **No recorded responses.** Unit tests inject a fake `acompletion` or a scripted
    `LLMProvider` (the `test` profile binds no LLM). Accuracy is measured by the live
    `fleetuw extraction eval`, behind `BudgetLLM` (`MAX_EVAL_USD`).

## Consequences
- ✅ Swapping model or provider (Ollama → Bedrock) is a models file and `pricing.yaml` change
  plus credentials; the reading logic is the same for both.
- ✅ On-prem runs cost nothing and send no data off the machine.
- ✅ Every VIN misread seen in the eval is caught and sent to a person.
- ⚠️ Slow on a laptop: 30–60 s a page, about 9–11 minutes for a typical package.
- ⚠️ The eval thresholds are unchanged; an occasional VIN misread fails its key-field gate even
  though intake flags it.
- ⚠️ Every eval document comes from one synthetic generator; real broker scans will do worse.
- ⚠️ LiteLLM releases often; it is pinned to one minor version.
- ⚠️ Bedrock's Qwen3-VL rejects a request over about 4 MB ("Request exceeds the maximum
  allowed size": 3.37 MB passed, 4.48 MB failed, 2026-12-11). A 300 dpi PNG of one scanned page
  is 3-4 MB, so every scan and multi-page form failed on AWS. `max_request_mb` in
  `config/models/aws.yaml` (3.2) makes `documents/identify.page_images` send grayscale JPEGs,
  lowering dpi (never below 150) and quality until the request fits; on-prem sends lossless
  PNGs, uncapped. With it the AWS eval scored 100% on every variant (2026-12-11).
- ℹ️ LiteLLM's Bedrock route accepted `response_format` for Qwen in that eval: every answer
  parsed against its schema.
- ℹ️ `aws` (`config/models/aws.yaml`): `bedrock/qwen.qwen3-vl-235b-a22b`, in-region only, so
  the adapter sends `aws_region_name` (`AWS_REGION`) and LiteLLM signs with boto3's
  credentials (the ECS task role). `extract_vision.max_tokens` is 8192, the model's output cap
  on Bedrock. No `context_window` or `max_concurrency`: both are Ollama-only concerns.

## Alternatives considered
- **A LiteLLM proxy service.** One more container to run, for no gain with one caller.
- **A hand-written OpenAI-compatible client on httpx.** Covers Ollama, but Bedrock would need
  a second adapter.
- **Rendering PDFs to images inside the adapter.** Keeps the adapter to transport only;
  how scans become images belongs to the document reading code.
- **Reading flattened PDFs from the text layer.** Cheaper (about 5k tokens a form against 17k),
  but the text layer loses table geometry: the model swapped date of birth and hire date on a
  21-driver ACORD 163, and no prompt fixed it.
- **Re-reading failing VINs on a hosted model.** Not wanted on-prem; a person reviews them.
