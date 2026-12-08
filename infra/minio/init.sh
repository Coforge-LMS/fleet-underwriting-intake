#!/bin/sh
# minio-init (idempotent): buckets, inbox → API webhook notification.
# Source of truth for names: src/fleetuw/config/infra.py (checked by tests/unit/test_infra_constants.py).
set -eu

export MC_CONFIG_DIR=/tmp/.mc
mc alias set local "http://${MINIO_HOST:-minio:9000}" "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null

for bucket in submissions-inbox artifacts telemetry; do
  mc mb --ignore-existing "local/${bucket}"
done

# PUT of {sid}/manifest.json in the inbox calls the API webhook, which runs intake.
ARN="arn:minio:sqs::PRIMARY:webhook"
if mc event ls local/submissions-inbox "$ARN" | grep -q "manifest.json"; then
  echo "inbox notification already configured"
else
  mc event add local/submissions-inbox "$ARN" --event put --suffix manifest.json
fi

echo "minio-init: done"
mc ls local
