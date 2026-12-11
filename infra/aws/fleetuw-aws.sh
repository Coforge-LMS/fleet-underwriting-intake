#!/usr/bin/env bash
# The fleetuw intake pipeline on AWS (docs/aws-runbook.md). The resources are the CloudFormation
# stack "fleetuw" (infra/aws/fleetuw.yaml); this script does what CloudFormation cannot.
#
#   infra/aws/fleetuw-aws.sh up     deploy or update the stack, push the worker image, upload the
#                                   email collector's code
#   infra/aws/fleetuw-aws.sh run    start one extra worker task that drains the queue, wait, show
#                                   its log (not needed while the always-on worker runs)
#   infra/aws/fleetuw-aws.sh down   empty the buckets, then delete the stack
#
# Uses your AWS CLI login, e.g. `aws sso login --profile coforge-sandbox` and
# AWS_PROFILE=coforge-sandbox. Optional: AWS_REGION (default: the profile's region),
# S3_BUCKET_PREFIX (default: fleetuw-<account id>-). For `up`, each kept from the last deploy
# when not set: TESTMAIL_PARAMETER_PATH (where Parameter Store holds the collector's apikey,
# namespace and allowed-senders; first default /fleetuw/testmail/), COLLECTOR_SCHEDULE=ENABLED
# or DISABLED (first DISABLED), WORKER_COUNT=1 or 0 for the always-on worker (first 0).
set -euo pipefail

STACK=fleetuw
TESTMAIL_SETTINGS="apikey namespace allowed-senders" # what the collector reads; apikey a SecureString
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

say() { printf '\n== %s\n' "$*"; }
output() { # output <name>: a stack output
  aws cloudformation describe-stacks --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
stack_status() {
  aws cloudformation describe-stacks --stack-name "$STACK" \
    --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true
}
failed_events() {
  aws cloudformation describe-stack-events --stack-name "$STACK" --max-items 20 --output table \
    --query "StackEvents[?contains(ResourceStatus,'FAILED')].[LogicalResourceId,ResourceStatusReason]"
}

cfg() {
  export AWS_PAGER=""
  REGION=${AWS_REGION:-$(aws configure get region || true)}
  REGION=${REGION:-us-east-1}
  export AWS_REGION=$REGION AWS_DEFAULT_REGION=$REGION
  ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
  PREFIX=${S3_BUCKET_PREFIX:-fleetuw-$ACCOUNT-}
  echo "account $ACCOUNT, region $REGION, stack $STACK, bucket prefix $PREFIX"
}

deploy() { # deploy [Parameter=value ...]: create or update the stack
  say "Deploying stack $STACK (the first time takes 5 to 10 minutes)"
  aws cloudformation deploy --stack-name "$STACK" \
    --template-file "$ROOT/infra/aws/fleetuw.yaml" --capabilities CAPABILITY_IAM \
    --no-fail-on-empty-changeset --tags project=fleetuw \
    --parameter-overrides "BucketPrefix=$PREFIX" "AvailabilityZone=$AZ" "ImageTag=$TAG" \
    ${PARAMS[@]+"${PARAMS[@]}"} "$@" || # bash 3.2 (macOS) calls an empty array unbound
    { failed_events; exit 1; }
}

push_image() {
  say "Building and pushing the worker image (linux/arm64, Dockerfile target tools)"
  local repo
  repo=$(output RepositoryUri)
  aws ecr get-login-password | docker login --username AWS --password-stdin "${repo%%/*}"
  docker buildx build --platform linux/arm64 --target tools \
    --file "$ROOT/docker/python.Dockerfile" \
    --build-arg "REVISION=$(git -C "$ROOT" rev-parse HEAD)" \
    --tag "$repo:$TAG" --push "$ROOT"
}

up() {
  if [ "$(stack_status)" = ROLLBACK_COMPLETE ]; then # a failed first create: it cannot be updated
    say "Removing the stack left by a failed first deploy"
    aws cloudformation delete-stack --stack-name "$STACK"
    aws cloudformation wait stack-delete-complete --stack-name "$STACK"
  fi
  # Parameters not given keep their last value (aws cloudformation deploy's default).
  PARAMS=()
  [ -z "${TESTMAIL_PARAMETER_PATH:-}" ] || PARAMS+=("TestmailParameterPath=$TESTMAIL_PARAMETER_PATH")
  [ -z "${COLLECTOR_SCHEDULE:-}" ] || PARAMS+=("CollectorSchedule=$COLLECTOR_SCHEDULE")
  local first="" zip path
  [ -n "$(stack_status)" ] || first=1
  # Not every zone offers Bedrock's endpoint: take the first that does.
  AZ=$(aws ec2 describe-vpc-endpoint-services \
    --service-names "com.amazonaws.$REGION.bedrock-runtime" \
    --query 'ServiceDetails[0].AvailabilityZones[0]' --output text)
  TAG=$(git -C "$ROOT" rev-parse --short HEAD)
  git -C "$ROOT" diff --quiet HEAD || TAG="$TAG-dirty" # uncommitted changes are in the image

  # CloudFormation waits for the worker service to run the task definition's image, so the
  # image must be in ECR before the deploy that names it. The first time, the stack creates
  # the repository: deploy with no worker, push, then start the worker.
  if [ -n "$first" ]; then
    deploy WorkerCount=0
    push_image
    [ "${WORKER_COUNT:-0}" = 0 ] || deploy "WorkerCount=$WORKER_COUNT"
  else
    push_image
    deploy ${WORKER_COUNT:+"WorkerCount=$WORKER_COUNT"}
  fi

  say "Uploading the email collector's code (infra/testmail-collector)"
  zip="$(mktemp -d)/collector.zip"
  python3 -c 'import sys, zipfile
with zipfile.ZipFile(sys.argv[2], "w") as z:
    z.write(sys.argv[1], "index.py")  # the template'"'"'s handler is index.lambda_handler
' "$ROOT/infra/testmail-collector/lambda_function.py" "$zip"
  aws lambda update-function-code --function-name "$(output Collector)" \
    --zip-file "fileb://$zip" --query LastModified --output text
  aws lambda wait function-updated --function-name "$(output Collector)"
  path=$(aws cloudformation describe-stacks --stack-name "$STACK" --output text \
    --query "Stacks[0].Parameters[?ParameterKey=='TestmailParameterPath'].ParameterValue")
  for name in $TESTMAIL_SETTINGS; do # names only: values are never read here
    aws ssm get-parameter --name "$path$name" --query Parameter.Name --output text >/dev/null 2>&1 ||
      echo "NOTE: no $path$name yet: store it before switching the collector on (docs/aws-runbook.md)"
  done

  say "Done. For fleetuw commands on your laptop:"
  echo "export FLEETUW_ENV=aws AWS_REGION=$REGION S3_BUCKET_PREFIX=$PREFIX INTAKE_QUEUE_URL=$(output QueueUrl)"
  echo "Always-on workers: $(aws ecs describe-services --cluster "$(output Cluster)" \
    --services "$(output WorkerService)" --query 'services[0].desiredCount' --output text)"
}

run() {
  [ -n "$(stack_status)" ] || { echo "no stack $STACK: run 'up' first" >&2; exit 1; }
  local cluster task_def subnet sg log_group task
  cluster=$(output Cluster)
  task_def=$(output TaskDefinition)
  subnet=$(output Subnet)
  sg=$(output TaskSecurityGroup)
  log_group=$(output LogGroup)

  say "Starting a one-off worker task (it drains the queue, then exits)"
  task=$(aws ecs run-task --cluster "$cluster" --task-definition "$task_def" \
    --launch-type FARGATE --count 1 \
    --overrides '{"containerOverrides":[{"name":"worker","command":["fleetuw","intake","worker","--drain"]}]}' \
    --network-configuration "awsvpcConfiguration={subnets=[$subnet],securityGroups=[$sg],assignPublicIp=DISABLED}" \
    --query 'tasks[0].taskArn' --output text)
  [ "$task" != None ] || { echo "run-task started nothing" >&2; exit 1; }
  echo "task ${task##*/}; waiting for it to stop (up to 10 minutes)..."
  aws ecs wait tasks-stopped --cluster "$cluster" --tasks "$task" ||
    echo "still running after 10 minutes: follow it with aws logs tail $log_group --follow"
  aws ecs describe-tasks --cluster "$cluster" --tasks "$task" --output table \
    --query 'tasks[0].{status:lastStatus,stopCode:stopCode,reason:stoppedReason,exitCode:containers[0].exitCode}'

  say "Worker log"
  aws logs tail "$log_group" --since 1h --format short \
    --log-stream-names "worker/worker/${task##*/}" || true
}

down() {
  [ -n "$(stack_status)" ] || { echo "no stack $STACK in $REGION: nothing to delete"; exit 0; }
  local inbox artifacts raw answer
  inbox=$(output InboxBucket)
  artifacts=$(output ArtifactsBucket)
  raw=$(output RawEmailBucket)
  PREFIX=${inbox%submissions-inbox} # the stack's own, even if S3_BUCKET_PREFIX differs now
  echo "This deletes the stack $STACK in $REGION, including the buckets $inbox,"
  echo "$artifacts and $raw, and every object in them. It cannot be undone."
  read -r -p "Type the bucket prefix ($PREFIX) to confirm: " answer
  [ "$answer" = "$PREFIX" ] || { echo "cancelled"; exit 1; }

  say "Emptying the buckets (CloudFormation deletes only empty ones)"
  for b in $inbox $artifacts $raw; do
    aws s3 rm "s3://$b" --recursive --quiet || true # already gone
  done
  say "Deleting stack $STACK (5 to 10 minutes, mostly the VPC endpoints)"
  aws cloudformation delete-stack --stack-name "$STACK"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK" ||
    { failed_events; exit 1; }
  say "Done: the stack is gone. The collector's settings in Parameter Store were never in it: kept."
}

case "${1:-}" in
  up | run | down) cfg && "$1" ;;
  *) sed -n '2,16p' "$0" && exit 1 ;;
esac
