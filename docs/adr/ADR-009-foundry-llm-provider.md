# ADR-009: Claude on Microsoft Foundry

- **Status:** Accepted · **Date:** 2026-12-02 · **Updated:** 2026-12-08

## Context
The client's LLM provider is **Microsoft Foundry** (Azure). Its Claude deployments are
`claude-sonnet-5-5` and `claude-haiku-5-5`; Opus is not deployed. Foundry serves the Messages
API with PDF input, structured outputs, prompt caching and effort, at Anthropic's list prices.
It has **no Batches API** and **no server-side refusal fallbacks**.

## Decision
1. **Provider.** `ClaudeLLM` builds an `anthropic.AsyncAnthropicFoundry` client per model
   family. Haiku and Sonnet are deployed on **different Foundry resources with different
   keys**, so `ANTHROPIC_FOUNDRY_{HAIKU,SONNET,OPUS}_RESOURCE` / `_API_KEY` route each request
   by its model. A family without its own variables falls back to `ANTHROPIC_FOUNDRY_RESOURCE`
   (or a full `ANTHROPIC_FOUNDRY_BASE_URL`) and `ANTHROPIC_FOUNDRY_API_KEY`. A resource may be
   given as a bare name or as an endpoint URL pasted from the portal; only the URL's first host
   label is used. `LLM_BACKEND=anthropic` switches to the first-party API with no code change.
   Deployment names default to the model ids; `config/models.yaml` can map a tier to a
   differently named deployment.
2. **Structured outputs** use `messages.create` with
   `output_config={"effort", "format": {"type": "json_schema", "schema": ...}}` and explicit
   Pydantic validation. Not `messages.parse`: it raises on a refusal or a truncated answer, and
   the call's usage (which is still billed) is lost. Forced `tool_choice` is a 400 on 5.5.
   Answer models are derived from the ACORD field maps (`documents/llm_schema.py`): every
   property required, `""` for blank, no unions or nulls.
3. **Refusals** (no Foundry fallbacks) come back as `value=None`, logged with `stop_details`.
   The cascade escalates text → vision; a failed vision read is a partial extraction plus
   `DQ_LOW_CONFIDENCE`, never a crashed run. The failed attempt is still billed.
4. **PII.** `PiiRedactingLLM` masks labelled dates of birth, licence numbers and SSNs in text
   blocks, except for forms whose field map reads them. Document and image blocks are never
   altered; identification sends header/footer crops only.
5. **No recorded responses.** Unit tests inject scripted fakes (the `test` adapter profile
   binds no LLM); the `local` profile calls live Claude. Accuracy is measured by
   `fleetuw extraction eval`, which runs live behind `BudgetLLM`: it refuses the next call once
   the metered spend reaches `MAX_EVAL_USD` (default $5).

## Consequences
- ✅ One env var flips Foundry ↔ first-party.
- ✅ Every call is metered, including cache tokens; refusals and retries are visible cost.
- ⚠️ No Batches: the eval runs synchronous calls (about $0.40 for the default set, measured
  2026-12-08).
- ⚠️ Nothing checks a prompt or field-map change automatically: run `make extraction-eval`
  after making one.
- ⚠️ Foundry's model availability lags the first-party API; a new model needs a deployment.

## Alternatives considered
- **`messages.parse`.** Simpler call site, but loses usage on exactly the calls that fail.
- **Recording responses for free, deterministic replay.** Removed on 2026-12-08 at the owner's
  request, so no LLM output is kept in the project. The cost is that accuracy is only checked
  when someone runs the live eval.
