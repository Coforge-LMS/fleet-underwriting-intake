"""Infrastructure names shared by code, init scripts and tests."""

from typing import Final

# Broker packages arrive here; a manifest PUT triggers intake (bucket notification → API webhook).
INBOX_BUCKET: Final = "submissions-inbox"
# Intake's output: ``extraction/{sid}/{run_id}.json`` and ``.report.json``.
ARTIFACTS_BUCKET: Final = "artifacts"
# OTel logs and traces, written by the collector's awss3 exporter (infra/otel-collector.yaml).
TELEMETRY_BUCKET: Final = "telemetry"

BUCKETS: Final[tuple[str, ...]] = (INBOX_BUCKET, ARTIFACTS_BUCKET, TELEMETRY_BUCKET)

# A PUT of this object in the inbox starts an intake run.
INBOX_TRIGGER_SUFFIX: Final = "manifest.json"
