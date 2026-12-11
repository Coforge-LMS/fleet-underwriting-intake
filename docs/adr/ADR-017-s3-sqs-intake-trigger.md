# ADR-017: On AWS, the inbox bucket starts intake through SQS

- **Status:** Accepted · **Date:** 2026-12-10

## Context
On-prem, MinIO posts each `manifest.json` PUT to the API webhook, and the API runs intake in
the background (`api/inbox.py`). On AWS the intake container runs in a private subnet with no
inbound route, as a Fargate task. Something has to hand it each new package.

## Decision
1. **S3 event notification → SQS → worker.** The inbox bucket notifies the queue
   `fleetuw-intake` on `s3:ObjectCreated:*` with suffix `manifest.json`. `fleetuw intake
   worker` (`fleetuw.worker.IntakeWorker`) long-polls the queue through the SQS interface
   endpoint and runs intake for each manifest key.
2. **A `MessageQueue` port** (`ports/queue.py`) with one adapter, `SqsQueue`, and a contract
   suite. Tests run it over a stand-in SQS client, so the worker is tested without AWS and
   without a second, in-memory queue to keep in step.
3. **The worker parses S3 events itself.** The webhook keeps its own MinIO event models; the
   two share only `agents.intake.intake_input` (manifest → run inputs). S3 events carry the
   real (prefixed) bucket name; the store is addressed by the logical name.
4. **Delete unless a retry can help.** Skipped, rejected, duplicate, done and failed (no usable
   extract) messages are deleted; any other error leaves the message to be redelivered after
   the visibility timeout, and the queue dead-letters it after 3 receives.
5. **At-least-once is handled by the run id.** The run id is the manifest's sha256 prefix, so
   a redelivery targets the same keys. The worker skips a run whose report exists, which saves
   Bedrock tokens; this needs `s3:ListBucket` on the artifacts bucket (not limited to a prefix), since without it S3
   answers a HEAD on a missing key with 403.
6. **A heartbeat** extends the message's visibility while intake runs: by `extend_s`
   (900 s), every `extend_s / 2` by default, so it renews well before the message reappears.
   An error reading the manifest (throttled, denied) is retried, not rejected, and the loop
   goes on.
7. **`--drain`** makes the worker exit when the queue is empty, so a lab run is a one-off
   `run-task` that costs only its minutes. Without it the worker suits an ECS service.

## Consequences
- ✅ The intake container needs no inbound network path, only outbound VPC endpoints.
- ✅ Failures are retried and then parked in a dead-letter queue instead of lost.
- ⚠️ One more interface endpoint (SQS), billed hourly while it exists.
- ⚠️ With `--drain`, a package that arrives after the task exits waits for the next run.
- ⚠️ On SIGTERM the worker finishes the current message, but ECS kills the task after its
  stop timeout (default 30 s, at most 120 s). A run cut short is redelivered after the
  visibility timeout. An idle worker can also sit in a long poll (up to 20 s) before it
  checks the stop flag.

## Alternatives considered
- **A webhook on AWS** (API Gateway or an ALB in front of the API): needs an inbound path
  into the VPC and an always-on service.
- **EventBridge Pipes from SQS to an ECS task per message:** no polling code, but more AWS
  pieces to learn and debug for one agent.
- **Lambda:** PyMuPDF, poppler and long Bedrock calls fit a container better.
