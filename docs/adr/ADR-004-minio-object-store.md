# ADR-004: MinIO as the S3-compatible object store

- **Status:** Accepted · **Date:** 2026-12-01 · **Updated:** 2026-12-08

## Context
Intake needs an object store that runs in Compose: for the inbox, where a new package must start
a run; for the extract and report that intake writes; and for the logs and traces the OTel
collector exports. A production carrier would use AWS S3 or an equivalent, so the code may depend
only on the S3 API.

## Decision
Use **MinIO** behind the `ObjectStore` port (`adapters/storage/s3_boto.py`, the same boto3 store as
Amazon S3, pointed at MinIO; tests use the in-memory adapter).
- Three buckets, listed in `config/infra.py` and created by the `minio-init` job:
  `submissions-inbox`, `artifacts` and `telemetry`.
- A bucket notification on `submissions-inbox` for a PUT of `*manifest.json` calls the API
  webhook (`POST /events/minio`), which runs intake. MinIO's persistent notification queue
  keeps events while the API is down.
- Writes skip identical bytes (`put_if_changed`), so re-dropping an unchanged package fires no
  event and starts no run.
- The collector writes OTLP JSON logs and traces to `telemetry` with its `awss3` exporter.
- **Image source:** MinIO stopped publishing community images to Docker Hub and Quay in 2025.
  We use **Chainguard's free MinIO builds** (`cgr.dev/chainguard/minio`,
  `cgr.dev/chainguard/minio-client`), pinned **by digest** because the free tier only
  publishes `latest` tags.

## Consequences
- ✅ Same API as S3: moving to AWS S3 is an adapter config change.
- ✅ The MinIO console is the one place to see packages, artifacts and telemetry.
- ⚠️ MinIO community edition is in maintenance mode. If Chainguard's builds stop, build MinIO
  from source or switch to another S3-compatible server (Garage, SeaweedFS, RustFS); only the
  Compose services and `minio-init` change.
- ⚠️ The Chainguard digests are bumped by hand.

## Alternatives considered
- **LocalStack S3.** Heavier, different notification semantics, no console.
- **SeaweedFS / Garage.** Viable fallbacks, but weaker bucket notifications for the inbox trigger.
- **Filesystem volumes.** No S3 API and no events.
