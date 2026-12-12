# AWS runbook: the full cloud pipeline

How to set up, run, watch, update and delete fleetuw intake on AWS. Every AWS resource is in
one CloudFormation template, [`infra/aws/fleetuw.yaml`](../infra/aws/fleetuw.yaml), deployed as
the stack `<prefix>pipeline`. A short script, [`infra/aws/fleetuw-aws.sh`](../infra/aws/fleetuw-aws.sh),
does the rest: it deploys the stack, builds the image, starts the worker and deletes it all.
Design: [ADR-017](adr/ADR-017-s3-sqs-intake-trigger.md). Settings and worker behaviour:
[runbook](runbook.md#aws).

```
broker email ──▶ testmail.app ◀──(every minute)── Lambda <prefix>collector
                                                    │  raw email ──▶ S3 <prefix>raw-email (30 days)
laptop: fleetuw inbox drop SID                      │
   │  PUT <prefix>submissions-inbox/SID/*.pdf, *.xlsx, email.eml, then manifest.json
   ▼                                                ▼
S3 inbox bucket ──(event: ObjectCreated, suffix manifest.json)──▶ SQS <prefix>intake
                                                                    │  3 failed tries
                                                                    ├──────────────▶ <prefix>intake-dlq
                                                                    ▼
                               ECS Fargate worker: the always-on service (WORKER_COUNT=1),
                               or a one-off `fleetuw-aws.sh run` task that drains the queue
                               (private subnet, no internet; VPC endpoints only)
                                    │                         │
                                    ▼                         ▼
                      Bedrock: Qwen3-VL-235B       S3 <prefix>artifacts/extraction/SID/
                                                     {run_id}.json, {run_id}.report.json
                                    logs ──▶ CloudWatch /ecs/<prefix>worker
```

**CloudFormation** creates the resources a template describes as one unit, a **stack**, in
the right order. It remembers what it made: deploying again changes only what differs, a
failed change is rolled back, and deleting the stack deletes everything in it. The
CloudFormation console shows each resource and every event, which is the first place to look
when something fails.

## 1. Before you start

| You need | Check with |
|---|---|
| A testmail.app API key and namespace (for the email front door) | testmail.app console |
| AWS CLI v2, signed in | `aws sso login --profile coforge-sandbox`, then `export AWS_PROFILE=coforge-sandbox` and `aws sts get-caller-identity` |
| Docker with buildx (Docker Desktop) | `docker buildx version` |
| uv and python3 | `uv --version`, `python3 --version` |
| The licensed ACORD blanks (for `inbox drop`) | `ls .cache/acord` lists acord125, 127, 129, 163; if not, `make fetch-acord` |
| Bedrock access to Qwen3-VL in your region | `aws bedrock list-foundation-models --by-provider qwen --query "modelSummaries[].modelId"` lists `qwen.qwen3-vl-235b-a22b` |

The region comes from `AWS_REGION`, or else your profile's region (us-east-1 for
`coforge-sandbox`). Qwen3-VL-235B is offered in-region only, for example us-east-1, us-east-2
and us-west-2.

Your login needs rights to use CloudFormation and to create the IAM, S3, SQS, EC2 (VPC), ECR,
ECS and CloudWatch Logs resources in the template. The sandbox's administrator role has them.
Every resource name starts with the prefix (`S3_BUCKET_PREFIX`, section 3), so the account's
naming rule holds and each prefix gets one stack per
account and region.

## 2. Cost

| Piece | Cost while it exists |
|---|---|
| 5 interface VPC endpoints (SQS, Bedrock, ECR API, ECR images, Logs), one zone | about $0.05 an hour, **$1.20 a day**, even when idle |
| Fargate task, ARM64, 1 vCPU, 3 GB | about $0.04 an hour while it runs: **about $1 a day with the always-on worker** (`WORKER_COUNT=1`); with 0, only during `run` |
| Bedrock Qwen3-VL-235B | about $0.26 for the whole eval set (48 documents, `config/pricing.yaml` rate) |
| Collector Lambda, every minute, with the schedule on | about 43,000 short runs a month: within Lambda's free tier, otherwise cents |
| S3, SQS, ECR, CloudWatch Logs, the S3 gateway endpoint, the stack itself | cents a month at lab volume |

Left up all the time, with the collector on and one always-on worker, the pipeline costs
about $2.20 a day (about $66 a month) plus Bedrock per package. For occasional sessions
instead, run `down` (section 8) after each one.

## 3. Set up everything

```bash
export AWS_PROFILE=coforge-sandbox          # and AWS_REGION, if not the profile's
export S3_BUCKET_PREFIX=cohort2-team-natalie-underwriting-   # every name starts with it
infra/aws/fleetuw-aws.sh up
```

**The collector's settings** live in Parameter Store, outside the stack (CloudFormation cannot
create the encrypted API key, and the other two sit beside it). Store them once per account
and region, under a path of your choice, `/fleetuw/testmail/` by default:

```bash
P=/fleetuw/testmail/
read -rs KEY && aws ssm put-parameter --name ${P}apikey --type SecureString --value "$KEY" && unset KEY
aws ssm put-parameter --name ${P}namespace --type String --value <testmail namespace>
aws ssm put-parameter --name ${P}allowed-senders --type String --value ana@broker.com,broker.co.uk
```

`read -rs` waits, without showing anything, for you to paste the key and press Enter, so it
stays out of your shell history and out of any file (a key file would also add a trailing
newline, which testmail rejects). Allowed senders are addresses (`ana@broker.com`) or domains
(`broker.com`); never a shared domain like `gmail.com`. To use settings stored elsewhere, for
example by an earlier manual setup, pass their path once:
`TESTMAIL_PARAMETER_PATH=/cohort2-team-natalie-underwriting/testmail/ infra/aws/fleetuw-aws.sh up`.

The first `up` takes about 10 minutes: CloudFormation creates the resources, mostly waiting
for the VPC endpoints, then the image is built and pushed. Later runs take a minute or two.
At the end it prints the variables your laptop needs (section 4).

`up` does four things:

1. Picks the first availability zone that offers Bedrock's endpoint (not every zone does).
2. Builds the worker image and pushes it to the stack's ECR repository (section 3.5), then
   deploys the stack. The image goes first because CloudFormation waits for the always-on
   worker to start on the new image. On the very first deploy the repository does not exist
   yet, so `up` deploys with no worker, pushes, then deploys again to start the worker. The
   deploy command:

   ```bash
   aws cloudformation deploy --stack-name <prefix>pipeline --template-file infra/aws/fleetuw.yaml \
     --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset --tags project=fleetuw \
     --parameter-overrides BucketPrefix=<prefix> AvailabilityZone=<zone> ImageTag=<git sha>
   ```

   `CAPABILITY_IAM` acknowledges that the stack creates IAM roles. If the deploy fails, the
   script prints the failed resources and their reasons.
3. Uploads the email collector's code to its Lambda (section 3.7), and warns about any of its
   three settings not stored yet.
4. Prints the variables for your laptop, and how many always-on workers run.

| Parameter | Value |
|---|---|
| `BucketPrefix` | `S3_BUCKET_PREFIX`: the start of every name, `cohort2-team-natalie-underwriting-` in the sandbox (default `fleetuw-<account id>-`). Lowercase letters, digits and hyphens, ending in `-`, at most 42 characters. Set it for every command: the stack is found by it, and another prefix is another stack |
| `AvailabilityZone` | chosen by the script |
| `ImageTag` | the git commit, with `-dirty` when there are uncommitted changes |
| `TestmailParameterPath` | `TESTMAIL_PARAMETER_PATH`: where Parameter Store holds the collector's `apikey`, `namespace` and `allowed-senders`; `/fleetuw/testmail/` when first created |
| `CollectorSchedule` | `COLLECTOR_SCHEDULE`: `ENABLED` or `DISABLED`; off when first created |
| `WorkerCount` | `WORKER_COUNT`: `1` for the always-on worker, `0` for none; 0 when first created |

To see what a deploy would change before it does, without changing anything:

```bash
aws cloudformation deploy ... --no-execute-changeset     # the same command, plus this flag
aws cloudformation describe-change-set --stack-name <prefix>pipeline --change-set-name <name it prints>
```

What the stack contains, section by section in the template:

### 3.1 S3 buckets

`<prefix>submissions-inbox` and `<prefix>artifacts`, both private: every public access setting
blocked, objects encrypted by default (SSE-S3).

```bash
aws s3api get-public-access-block --bucket <prefix>artifacts
```

### 3.2 SQS queues and the inbox notification

- `<prefix>intake-dlq` keeps failed messages for 14 days.
- `<prefix>intake`:
  - **Visibility timeout 900 s:** a received message stays hidden for 15 minutes. The worker
    renews it every 450 s while intake runs, so it must be at least that long, or a second
    worker could pick up the same package (SQS's default is only 30 s).
  - **Long polling 20 s:** one receive waits up to 20 s for a message, instead of many empty
    requests.
  - **Redrive policy:** after 3 failed deliveries a message moves to the dead-letter queue.
  - **Queue policy:** only the inbox bucket, in this account, may send messages.
- The inbox bucket notifies the queue for every new object whose key ends in `manifest.json`.
  `inbox drop` uploads the manifest last, so the files it lists are already there. Creating
  the notification makes S3 send one `s3:TestEvent` message; the worker deletes it without
  running anything.

```bash
aws sqs get-queue-attributes --queue-url <queue url> --attribute-names All
aws s3api get-bucket-notification-configuration --bucket <prefix>submissions-inbox
```

### 3.3 IAM roles

| Role (logical name) | Used by | Allows |
|---|---|---|
| `ExecutionRole` | ECS, to start the task | pull the image from ECR, write logs (AWS managed `AmazonECSTaskExecutionRolePolicy`) |
| `TaskRole` | the worker's code (boto3, LiteLLM) | read the inbox; read and write `artifacts/extraction/*`; list both buckets; `bedrock:InvokeModel` on Qwen3-VL only; receive, delete and extend messages on `<prefix>intake` |

CloudFormation names the roles after the stack: `<prefix>pipeline-ExecutionRole-<random>` and
`<prefix>pipeline-TaskRole-<random>`.
Both trust only `ecs-tasks.amazonaws.com` in this account. No access keys exist anywhere: the
task gets short-lived credentials for its role from ECS.

**Why list the buckets:** without `s3:ListBucket`, S3 answers a request for a missing object
with 403 (access denied) instead of 404 (not found). A missing manifest would then look like
a permission error, and the worker's "report already exists?" check would fail. The permission
covers the whole bucket: limited to a prefix, it does not change that answer.

The model ID is in the template's `Mappings` section and must match `config/models/aws.yaml`;
`tests/unit/test_infra_constants.py` fails if they differ.

```bash
aws iam list-role-policies --role-name <task role name>     # from the stack's Resources tab
```

### 3.4 Network

The worker runs in a **private subnet**: no route to the internet, and nothing can connect in.
It reaches AWS services through **VPC endpoints**, private entrances to each service inside
the VPC.

| Piece | Details |
|---|---|
| VPC `<prefix>intake` | 10.42.0.0/16, DNS support and DNS hostnames on (needed for the endpoints' private DNS) |
| Subnet | 10.42.1.0/24 in the chosen zone, with a route table that has only the local route |
| Security group `<prefix>worker` | the worker: no inbound rules |
| Security group `<prefix>endpoints` | HTTPS (443) in, from the VPC only |
| Gateway endpoint: S3 | free; also carries the image layers ECR keeps in S3 |
| Interface endpoints | `sqs`, `bedrock-runtime`, `ecr.api`, `ecr.dkr`, `logs`, with private DNS, so the normal service names resolve to them |

```bash
aws ec2 describe-vpc-endpoints --filters Name=tag:aws:cloudformation:stack-name,Values=<prefix>pipeline \
  --query 'VpcEndpoints[].[ServiceName,State]' --output table
```

One zone keeps the lab cheap. If that zone has an outage, the worker cannot start until it
recovers.

### 3.5 Image

The ECR repository `<prefix>worker` scans each pushed image for known vulnerabilities, and is emptied
when the stack is deleted. The worker image is the `tools` target of
`docker/python.Dockerfile`, built for linux/arm64, which Fargate runs on Graviton at a lower
price and which a Mac with Apple silicon builds natively. It holds the code and `config/`,
never the licensed ACORD blanks; the worker does not need them.

```bash
aws ecr get-login-password | docker login --username AWS --password-stdin <account>.dkr.ecr.<region>.amazonaws.com
docker buildx build --platform linux/arm64 --target tools -f docker/python.Dockerfile \
  -t <repository uri>:<git sha> --push .
aws ecr describe-images --repository-name <prefix>worker --query 'imageDetails[].imageTags'
```

The stack's task definition already points at `<repository uri>:<git sha>` when the push
happens; ECS looks for the image only when a task starts.

### 3.6 Logs, cluster, task definition

- Log group `/ecs/<prefix>worker`, kept 14 days.
- ECS cluster `<prefix>intake`: only a name for Fargate tasks to run in; it costs nothing.
- Task definition `<prefix>worker`: Fargate, ARM64, 1 vCPU, 3 GB, the two roles, logs to the
  log group, and `StopTimeout` 120 s (Fargate's maximum: time to finish the current message
  on stop). The container runs `fleetuw intake worker`, which waits on the queue until it is
  stopped; `run` starts it with `--drain` instead, so it exits once the queue is empty. Its
  environment:

| Variable | Value |
|---|---|
| `FLEETUW_ENV` | `aws` |
| `AWS_REGION` | the region |
| `S3_BUCKET_PREFIX` | the prefix |
| `INTAKE_QUEUE_URL` | the queue's URL |
| `LOG_LEVEL` | `INFO` |
| `LITELLM_LOCAL_MODEL_COST_MAP` | `True`: LiteLLM uses its bundled model list instead of downloading it, which a subnet with no internet cannot do |

A new image tag makes a new task definition revision; `run` starts the stack's current one.

- ECS service `<prefix>worker`: keeps `WorkerCount` workers running in the private
  subnet, and starts a new one if one stops. With 1, a package is picked up within seconds of
  its manifest arriving, so emails flow through with nothing to start by hand. A deploy that
  changes the image replaces the worker: ECS starts the new one, then stops the old one, which
  finishes its current message first (within the 120 s stop timeout). If the new worker keeps
  failing to start, the **circuit breaker** rolls the service back to the last working version
  and the stack update fails in minutes, instead of waiting for hours.

```bash
WORKER_COUNT=1 infra/aws/fleetuw-aws.sh up      # start the always-on worker; 0 stops it
aws ecs describe-services --cluster <prefix>intake --services <prefix>worker \
  --query 'services[0].[desiredCount,runningCount,deployments[0].rolloutState]'
```

### 3.7 Email front door (the collector)

Brokers email the testmail.app namespace. Every minute, EventBridge Scheduler runs the Lambda
`<prefix>collector`, which, for each email of the last 24 hours not yet saved:

1. checks the sender: on the `allowed-senders` setting, and proven by testmail's SPF check for
   the From address's domain;
2. writes the PDF and `.xlsx` attachments and the email itself (`email.eml`) to
   `<prefix>submissions-inbox/SUB-<year>-5001/` onwards (seed packages use 0001 to 0999);
3. saves the raw email to `<prefix>raw-email`, which marks it done;
4. writes `manifest.json` last, and that upload starts intake (section 3.2).

An email that fails a check is saved with its reason and gets no package: `unreadable`,
`no-pdf`, `rejected-sender` or `unverified-sender`. The code and its limits are in
`infra/testmail-collector/lambda_function.py`.

| Piece | Details |
|---|---|
| Bucket `<prefix>raw-email` | private; objects deleted after 30 days |
| Parameters `<path>apikey` (SecureString), `<path>namespace`, `<path>allowed-senders` | stored by hand (section 3); not in the stack, so `down` keeps them |
| Lambda `<prefix>collector` | Python 3.12, ARM64, 256 MB, 60 s, **one run at a time** (reserved concurrency 1: submission ids are picked by listing the inbox). Outside the VPC, since it needs the internet to reach testmail.app |
| Its role | read `<path>*` in Parameter Store; read, write and list the raw bucket; write and list the inbox; write its own logs |
| Log group `/aws/lambda/<prefix>collector` | kept 14 days |
| Schedule `<prefix>collector-every-minute` | `rate(1 minute)`, no retries (the next minute is the retry), invoked through its own role |

The stack creates the function with a placeholder, because the real file is over
CloudFormation's 4 KB limit for inline code; `up` then uploads `lambda_function.py` (as
`index.py`, the template's handler). Turn the schedule on once the three settings are stored:

```bash
COLLECTOR_SCHEDULE=ENABLED infra/aws/fleetuw-aws.sh up     # DISABLED to stop it
aws lambda invoke --function-name <prefix>collector /dev/stdout   # or run it once by hand
```

A run prints its counts: `{"listed": 3, "saved": 1, "submitted": 1, "failed": 0}`.

### 3.8 Stack outputs

The script reads these instead of looking resources up. To see them:

```bash
aws cloudformation describe-stacks --stack-name <prefix>pipeline --query 'Stacks[0].Outputs' --output table
```

`QueueUrl`, `DeadLetterQueueUrl`, `RepositoryUri`, `Cluster`, `TaskDefinition`, `Subnet`,
`TaskSecurityGroup`, `InboxBucket`, `ArtifactsBucket`, `LogGroup`, `WorkerService`,
`RawEmailBucket`, `Collector`, `CollectorLogGroup`.

## 4. Run a package through the pipeline

**Fully automatic (a demo session):** turn on the collector and the always-on worker, then
send an email with the ACORD PDFs (and the driver schedule `.xlsx`) from an allowed address
to the testmail namespace:

```bash
COLLECTOR_SCHEDULE=ENABLED WORKER_COUNT=1 infra/aws/fleetuw-aws.sh up
aws logs tail /aws/lambda/<prefix>collector --follow   # "outcome": "submitted", SUB-<year>-50xx
aws logs tail /ecs/<prefix>worker --follow                      # the worker's "done" line for it
```

Within a minute the collector submits the email; seconds later the worker starts intake,
and a few minutes after that the extract and report are in the artifacts bucket (step 3
below). Without the always-on worker, start one with `run` (step 2 below).

**From your laptop**, with a generated package:

```bash
# The variables `up` printed at the end:
export FLEETUW_ENV=aws AWS_REGION=us-east-1 S3_BUCKET_PREFIX=cohort2-team-natalie-underwriting- \
  INTAKE_QUEUE_URL=https://sqs.us-east-1.amazonaws.com/<account>/<prefix>intake

uv run fleetuw inbox drop SUB-2026-0002    # 1. upload a package: the manifest PUT queues a message
infra/aws/fleetuw-aws.sh run               # 2. start a worker; it drains the queue and exits
aws s3 ls s3://${S3_BUCKET_PREFIX}artifacts/extraction/SUB-2026-0002/   # 3. the results
```

- **Step 1** renders a generated broker package from the ACORD blanks on your laptop and
  uploads it with your login. `SUB-2026-0001` is fillable (no LLM). `SUB-2026-0002` is
  flattened and `SUB-2026-0008` is scanned: both go to Bedrock.
- **Step 2** starts one Fargate task (not needed while the always-on worker runs: it picks the
  package up by itself), waits for it to stop (up to 10 minutes), then prints its
  status, exit code and log. Exit code 0 means the queue was drained. A cold start (pulling the
  image) takes about a minute before the first log line.
- **Step 3** lists `{run_id}.json` (the extract) and `{run_id}.report.json` (documents, DQ
  flags, cost). To read the report:

```bash
aws s3 cp s3://${S3_BUCKET_PREFIX}artifacts/extraction/SUB-2026-0002/<run_id>.report.json - | python3 -m json.tool
```

Drop several packages, then `run` once: one task handles them all. Dropping the same package
again rewrites nothing new: the run id is the manifest's hash, and the worker skips a run whose
report exists ("duplicate" in the log).

**Without ECS**, the same queue can be drained from your laptop, which is the quickest way to
tell a code problem from a network one:

```bash
uv run fleetuw intake worker --drain
```

## 5. Watch it

| To see | Command |
|---|---|
| A worker's log as it runs | `aws logs tail /ecs/<prefix>worker --follow` |
| What the collector did with each email | `aws logs tail /aws/lambda/<prefix>collector --since 1h` (one JSON line per email: `saved`, `outcome`, `submission_id`, or `failed` with the error) |
| Whether the schedule is on | `aws scheduler get-schedule --name <prefix>collector-every-minute --query State` |
| Messages waiting, and in flight | `aws sqs get-queue-attributes --queue-url $INTAKE_QUEUE_URL --attribute-names ApproximateNumberOfMessages ApproximateNumberOfMessagesNotVisible` |
| Failed messages | the same, with the stack output `DeadLetterQueueUrl` |
| Running tasks | `aws ecs list-tasks --cluster <prefix>intake` |
| The always-on worker | `aws ecs describe-services --cluster <prefix>intake --services <prefix>worker --query 'services[0].[desiredCount,runningCount,events[:3].message]'` |
| Why a task stopped | `aws ecs describe-tasks --cluster <prefix>intake --tasks <task id> --query 'tasks[0].[stoppedReason,containers[0].reason,containers[0].exitCode]'` |
| What a run cost | `cost` in its report (section 4), at the `config/pricing.yaml` rate |
| The stack's resources and events | CloudFormation console, stack `<prefix>pipeline`, Resources and Events tabs |

Each message's outcome (`done`, `failed`, `duplicate`, `rejected`, `skipped`, `retry`) is a
log line with the message id; the [runbook](runbook.md#what-the-worker-does-with-a-message)
says what happens to the message after each.

**A message in the dead-letter queue** failed three times. Find its message id in the log, fix
the cause, then move it back: SQS console, `<prefix>intake-dlq`, "Start DLQ redrive", or

```bash
aws sqs start-message-move-task --source-arn <dlq arn>
```

## 6. Ship a change

```bash
git commit ...                     # the image tag is the commit
infra/aws/fleetuw-aws.sh up        # the new image, then a new task definition revision;
                                   # the always-on worker is replaced with the new version
```

For a change to the infrastructure, edit `infra/aws/fleetuw.yaml` and run `up`: CloudFormation
changes only what differs. Check the template first with `uvx cfn-lint infra/aws/fleetuw.yaml`.
Some changes replace a resource instead of updating it (a bucket name, the VPC's address
range); the change set preview in section 3 says so ("Replacement: True").

## 7. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `up` fails: the script prints a table of failed resources | The reason column says why. The first failure is the cause; later ones are usually "Resource creation cancelled". |
| A bucket fails with "already exists" | Another account owns that name. Choose another `S3_BUCKET_PREFIX`. |
| A queue fails with "deleted recently" | A queue with that name was deleted under 60 s ago. Wait a minute, run `up` again. |
| The first `up` failed, and the stack is `ROLLBACK_COMPLETE` | A failed first create cannot be updated. `up` deletes it and starts again by itself. |
| `up` fails at `docker login` or the build | Docker Desktop is not running, or your login expired: `aws sso login --profile coforge-sandbox`. |
| `run-task` mentions the ECS service-linked role | First ECS use in the account: `aws iam create-service-linked-role --aws-service-name ecs.amazonaws.com`, then retry. |
| Task stops with `CannotPullContainerError` | The image for this tag was not pushed (the build failed): run `up` again. If it was, check the `ecr.api`, `ecr.dkr` and S3 endpoints (section 3.4). |
| Task stops with `ResourceInitializationError` | The task cannot reach ECR or Logs: check the endpoints are `available`, and that `<prefix>endpoints` allows 443 from 10.42.0.0/16. |
| No messages handled (`0 messages`) after a drop | The notification did not fire: check it (section 3.2), and that the drop used the stack's prefix and region. |
| Log shows `AccessDenied` on `bedrock:InvokeModel` | Model access is missing in this region, or the template's model ID does not match `config/models/aws.yaml` (the test in section 3.3 checks this). |
| A document fails with `do not fit the 3.2 MB request limit` or `Request exceeds the maximum allowed size` | Its pages do not fit Bedrock's request limit even as JPEG at 150 dpi (`max_request_mb` in `config/models/aws.yaml`, ADR-016): the PDF has too many pages for one request. A person reads it; splitting long forms is not built. |
| Log shows `AccessDenied` on S3 (`HeadObject`, `PutObject`) | The drop used a different prefix from the stack's: compare `S3_BUCKET_PREFIX` with the `InboxBucket` output. |
| An LLM call hangs, then fails connecting to a non-AWS host | A library tried the internet, which the subnet has none of. Note the host from the log; LiteLLM's model list download is already off (`LITELLM_LOCAL_MODEL_COST_MAP`). |
| `up` fails with the worker service "circuit breaker" or `ServiceDeploymentFailed` | The new worker kept failing to start; the service is back on the last working version. Its stop reason: `aws ecs describe-services --cluster <prefix>intake --services <prefix>worker --query 'services[0].events[:5].message'`, then the task's log. |
| The always-on worker keeps restarting | It exits with an error at start: read the log (`aws logs tail /ecs/<prefix>worker --since 30m`). A missing setting, like `INTAKE_QUEUE_URL`, means re-run `up`. |
| Messages run twice | Two workers ran while the queue's visibility timeout was short. The stack sets 900 s; check `VisibilityTimeout` (section 3.2). |
| A run is cut off when the task stops | ECS stopped the task: the worker finishes its message only within the 120 s stop timeout. The message is redelivered after the visibility timeout. |
| `down` fails deleting a bucket | Something wrote to it after it was emptied (the collector, if its schedule is on): run `down` again. |
| `up` prints "NOTE: no <path>... yet" | A collector setting is missing at the stack's path: store it (section 3), or point the stack at where they are with `TESTMAIL_PARAMETER_PATH`. |
| The deploy fails on the Lambda's reserved concurrency | Reserving 1 would take the account below its unreserved minimum. Ask the cloud team for a higher Lambda concurrency quota. |
| Collector log: `ParameterNotFound` | A setting is missing at the stack's path (the NOTE above). |
| Collector log: `collector code not uploaded` | The placeholder ran: the upload after the deploy failed. Run `up` again. |
| Collector log: `testmail API: ...` | The key or namespace is wrong, or testmail is down. The next minute retries. |
| An email shows `rejected-sender` or `unverified-sender` | Not on the allowed list, or testmail's SPF check did not prove the From domain (section 3.7). |
| An email arrived but nothing was submitted | Check the collector's log line for it: `no-pdf` (no PDF attached), `unreadable`, or `failed` (retried next minute). A run that failed between saving the email and writing the manifest loses that submission: resend the email. |

## 8. Delete everything

```bash
infra/aws/fleetuw-aws.sh down
```

It asks you to type the stack's bucket prefix, empties **the three buckets (inbox, artifacts,
raw email), deleting every object in them** (CloudFormation deletes only empty buckets), then
deletes the stack, which removes everything else, the collector and its schedule included; the
image repository is emptied with it. The collector's three settings in Parameter Store are
not part of the stack, so they stay; delete them with `aws ssm delete-parameters --names
<path>apikey <path>namespace <path>allowed-senders` if you no longer need them. It takes 5 to 10 minutes, mostly
the VPC endpoints. Copy any extracts or reports you want to keep first:

```bash
aws s3 sync s3://${S3_BUCKET_PREFIX}artifacts ./artifacts-backup
```

The same delete from the console: empty the three buckets, then CloudFormation, stack `<prefix>pipeline`,
Delete.
