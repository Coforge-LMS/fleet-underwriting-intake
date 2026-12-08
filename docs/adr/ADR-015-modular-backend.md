# ADR-015: Enforced layers and by-name injection

- **Status:** Accepted · **Date:** 2026-12-03 · **Updated:** 2026-12-08

## Context
The backend is ports and adapters: intake depends on the `ObjectStore`, `LLMProvider`,
`FormIdentifier` and `DocumentExtractor` ports, and `config/adapters.yaml` chooses an adapter
for each. That only holds if something enforces it.

## Decision
1. **The layers are import-linter contracts** in `pyproject.toml`, run by `make lint`.
   - `domain` imports nothing else from `fleetuw`; `ports` import only `domain` and
     `contracts`.
   - `domain`, `contracts`, `ports`, `documents`, `agents` and `api` never reach
     `fleetuw.adapters`, directly or through another module.
   - `minio` and `anthropic` are imported only by adapters.
   - An exception is an `ignore_imports` line. An ignore that no longer matches an import fails
     the lint, so the list cannot go stale.
2. **Wiring is by name.** The container binds one adapter (plus decorators) per port from the
   active `ADAPTERS_PROFILE`. `Container.inject` calls a factory, such as `agents.intake.build`,
   with the ports and `settings` its parameters name.

## Consequences
- ✅ Swapping an adapter is a YAML change; tests swap in fakes with `override`.
- ⚠️ The composition roots (`config`, `cli`, `evals`, `seed`) may import adapters; keep
  business logic out of them.

## Rejected
- **A DI framework.** By-name injection covers one agent and four ports.
