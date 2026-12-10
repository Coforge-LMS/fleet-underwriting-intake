# ADR-015: Enforced layers and by-name injection

- **Status:** Accepted · **Date:** 2026-12-03 · **Updated:** 2026-12-10

## Context
The backend is ports and adapters: intake depends on the `ObjectStore`, `LLMProvider`,
`FormIdentifier` and `DocumentExtractor` ports (the AWS worker also on `MessageQueue`), and
`fleetuw.config.wiring` chooses an adapter for each. That only holds if something enforces it.

## Decision
1. **The layers are import-linter contracts** in `pyproject.toml`, run by `make lint`.
   - `domain` imports nothing else from `fleetuw`; `ports` import only `domain` and
     `contracts`.
   - `domain`, `contracts`, `ports`, `documents`, `agents`, `api` and `worker` never reach
     `fleetuw.adapters`, directly or through another module.
   - `minio`, `boto3`/`botocore`, `litellm` and `openai` are imported only by adapters.
   - An exception is an `ignore_imports` line. An ignore that no longer matches an import fails
     the lint, so the list cannot go stale.
2. **Wiring is plain code.** `fleetuw.config.wiring.build` constructs one adapter (plus
   decorators) per port for the environment (`FLEETUW_ENV`: `onprem` or `aws`), or
   in-memory fakes with no LLM under `ADAPTERS_PROFILE=test`, plus the forms registry and
   field maps, and callers pass them to `agents.intake.IntakeAgent`. It is the one `ignore_imports` exception to
   "never reach `fleetuw.adapters`".

## Consequences
- ✅ Swapping an adapter is a one-line change in `wiring.py`; tests pass fakes to `build`.
- ⚠️ The composition roots (`config`, `cli`, `evals`, `seed`) may import adapters; keep
  business logic out of them.

## Rejected
- **A DI framework.** Plain constructor calls cover one agent and four ports.
- **A YAML-configured container** (used until 2026-12-08): about 500 lines of code and tests
  for 4 ports and 2 profiles.
