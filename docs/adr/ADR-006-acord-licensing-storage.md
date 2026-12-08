# ADR-006: ACORD form licensing and storage

- **Status:** Accepted · **Date:** 2026-12-01 · **Updated:** 2026-12-08

## Context
Intake is built and tested on **real ACORD 125, 127, 129 and 163 forms**, so it sees what
production sees. ACORD forms are copyrighted and licensed (membership or licensed
agency-management software). Copying them into a container image, a shared bucket or source
control would redistribute them.

## Decision
- The blank forms live **only in `.cache/acord/`** on the machine that fetched them.
  - They are never written to MinIO or baked into images: `.dockerignore` excludes `.cache`
    and `*.pdf`. Compose mounts the cache into the `fetch-acord` (read-write) and
    `inbox-drop` (read-only) tool containers.
  - `make fetch-acord` downloads them from the licensee-supplied URLs in
    `config/acord/sources.yaml` and verifies each sha256.
  - Everything that needs them (`inbox drop`, `extraction eval`, `acord inventory`) reads only
    the cache, and fails with "run `make fetch-acord`" when a blank is missing or corrupt.
- The project itself holds only metadata: the URL list, field inventories
  (`contracts/acord/*_fields.json`), field maps (`config/acord/*.yaml`) and the edition
  registry (`config/acord/forms.yaml`).
- Packages filled from the blanks go only to the local, private `submissions-inbox`.
- Unit tests use fake blanks (`tests/support/acord.py`).

## Consequences
- ✅ No redistribution of licensed material.
- ⚠️ A fresh copy of the project cannot render packages until the blanks are fetched, or
  `.cache/acord/` is copied from a machine that has it.
- ⚠️ One field map per form **edition**: a new edition needs an inventory JSON, a map YAML and a
  `forms.yaml` entry, but no code.
- ⚠️ This directory is not a git repository. Before any `git init`, add a `.gitignore` for
  `.cache/` and `.env`: nothing else stops them from being committed.

## Alternatives considered
- **Recreate look-alike forms.** Avoids licensing, but intake would never meet a real form.
- **Keep the forms in a private repo.** Still redistribution, and access sprawls over time.
