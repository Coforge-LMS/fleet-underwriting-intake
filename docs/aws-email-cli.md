# Natalie underwriting: AWS CLI commands

Rebuilds the email front door under the `cohort2-team-natalie-underwriting-` prefix, creates
the "formatted emails" inbox bucket, and deletes the old `fleetuw-*` resources.
Run the steps **in order, one block at a time**, and read each result before the next.
Nothing here has been run yet.

Who does what:

- **Email side:** raw-email bucket, collector Lambda, its schedule and settings, the inbox bucket
  (formatted emails), and the inbox bucket's "manifest arrived → queue" rule.
- **Intake side:** the intake queue and its dead-letter queue (with the permission that lets
  the inbox bucket send to them), the worker and its role, and the artifacts bucket (intake's
  results). Step 7 has its commands.

---

## 0. Every new terminal: sign in and set the names

The commands work in zsh (the macOS default) and bash. In zsh, write `${ACCOUNT}:` rather than
`$ACCOUNT:` if you add your own: zsh reads `:r`, `:h` and the like after a variable as modifiers.

```bash
aws login

export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)   # check it's the project's account
P=cohort2-team-natalie-underwriting
TAG=fleetuw                         # value of the Project tag, the same on everything
REPO=$(git rev-parse --show-toplevel)   # run from inside the repo
WORK=$(mktemp -d)                    # scratch folder for the policy files and the zip
```

The tag key must stay `Project` (the budget waits on it); the value can be anything, as long
as it is the same everywhere.

---

## 1. Buckets: raw emails and formatted emails

The inbox bucket's name is fixed by the app: `S3_BUCKET_PREFIX` + `submissions-inbox`.

```bash
for b in $P-raw-email $P-submissions-inbox; do
  aws s3api create-bucket --bucket $b       # us-east-1 needs no location setting
  aws s3api put-public-access-block --bucket $b --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  aws s3api put-bucket-tagging --bucket $b --tagging "TagSet=[{Key=Project,Value=$TAG}]"
done

# Raw emails are a record only: delete them after 30 days (the rule's name now matches).
aws s3api put-bucket-lifecycle-configuration --bucket $P-raw-email --lifecycle-configuration \
  '{"Rules":[{"ID":"delete-after-30-days","Status":"Enabled","Filter":{},"Expiration":{"Days":30}}]}'
```

---

## 2. Parameter Store: the collector's settings

The API key is copied straight from the old parameter to the new one, so it never appears in
the terminal. Replace `<allowed-addresses>` with the exact addresses allowed to send packages,
separated by commas. A whole company domain (`broker.com`) is allowed too, but never a shared
one like `gmail.com`: that would let any Gmail user in.

```bash
aws ssm put-parameter --name /$P/testmail/apikey --type SecureString --tags Key=Project,Value=$TAG \
  --value "$(aws ssm get-parameter --name /fleetuw/testmail/apikey --with-decryption --query Parameter.Value --output text)" \
  --query Version
aws ssm put-parameter --name /$P/testmail/namespace --type String --tags Key=Project,Value=$TAG \
  --value "$(aws ssm get-parameter --name /fleetuw/testmail/namespace --query Parameter.Value --output text)" \
  --query Version
aws ssm put-parameter --name /$P/testmail/allowed-senders --type String --tags Key=Project,Value=$TAG \
  --value "<allowed-addresses>" --query Version
```

Each prints `1`.

---

## 3. The collector's role (what the Lambda is allowed to do)

```bash
cat > $WORK/lambda-trust.json <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
  "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
EOF

cat > $WORK/lambda-access.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "ReadTestmailSettings", "Effect": "Allow", "Action": "ssm:GetParameter",
     "Resource": "arn:aws:ssm:${AWS_REGION}:${ACCOUNT}:parameter/$P/testmail/*"},
    {"Sid": "SaveEmails", "Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject"],
     "Resource": "arn:aws:s3:::$P-raw-email/*"},
    {"Sid": "CheckWhatIsAlreadySaved", "Effect": "Allow", "Action": "s3:ListBucket",
     "Resource": "arn:aws:s3:::$P-raw-email"},
    {"Sid": "WritePackagesToTheInbox", "Effect": "Allow", "Action": "s3:PutObject",
     "Resource": "arn:aws:s3:::$P-submissions-inbox/SUB-*"},
    {"Sid": "FindTheNextSubmissionId", "Effect": "Allow", "Action": "s3:ListBucket",
     "Resource": "arn:aws:s3:::$P-submissions-inbox"}
  ]
}
EOF

aws iam create-role --role-name $P-testmail-collector-role \
  --assume-role-policy-document file://$WORK/lambda-trust.json --tags Key=Project,Value=$TAG \
  --query Role.Arn
aws iam attach-role-policy --role-name $P-testmail-collector-role \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole   # write logs
aws iam put-role-policy --role-name $P-testmail-collector-role \
  --policy-name $P-testmail-collector-access --policy-document file://$WORK/lambda-access.json
```

---

## 4. The collector Lambda

Wait about 15 seconds after step 3: a brand-new role takes a moment to reach Lambda, and
until then `create-function` fails with "cannot be assumed by Lambda" (just run it again).

```bash
(cd $REPO/infra/testmail-collector && zip -q $WORK/collector.zip lambda_function.py)

# The log group first, so the 2-week retention applies from the first run.
aws logs create-log-group --log-group-name /aws/lambda/$P-testmail-collector --tags Project=$TAG
aws logs put-retention-policy --log-group-name /aws/lambda/$P-testmail-collector --retention-in-days 14

aws lambda create-function --function-name $P-testmail-collector \
  --runtime python3.12 --architectures arm64 --handler lambda_function.lambda_handler \
  --role arn:aws:iam::${ACCOUNT}:role/$P-testmail-collector-role \
  --zip-file fileb://$WORK/collector.zip --memory-size 256 --timeout 60 \
  --environment "Variables={BUCKET=$P-raw-email,INBOX_BUCKET=$P-submissions-inbox,PARAM_PREFIX=/$P/testmail/}" \
  --tags Project=$TAG --query State

# One run at a time: submission ids are picked by listing the inbox.
aws lambda put-function-concurrency --function-name $P-testmail-collector \
  --reserved-concurrent-executions 1
```

Don't run the collector without this. Two overlapping runs (a slow run, or Lambda retrying a
failed one) can give two emails the same submission id, and one package then overwrites the
other. If `put-function-concurrency` says it would take the account below its unreserved
minimum, ask the cloud team for a higher Lambda concurrency quota before turning the
schedule on.

**Later code changes** (after editing `lambda_function.py`):

```bash
(cd $REPO/infra/testmail-collector && zip -q $WORK/collector.zip lambda_function.py)
aws lambda update-function-code --function-name $P-testmail-collector \
  --zip-file fileb://$WORK/collector.zip --query LastUpdateStatus
```

---

## 5. Test it once, by hand

Send one test email (a dummy PDF attached) from the allowed address to the testmail address,
then:

```bash
aws lambda invoke --function-name $P-testmail-collector --payload '{}' \
  --cli-binary-format raw-in-base64-out $WORK/out.json && cat $WORK/out.json; echo
aws s3 ls s3://$P-submissions-inbox/ --recursive
```

Expect `"submitted"` of at least 1, `"failed": 0`, and a `SUB-2026-5001/` folder (email
submissions start at 5001; lower ids belong to the seed packages) holding the PDF,
`email.eml` and `manifest.json`. `submitted` is more than 1 when earlier emails from allowed
senders are still in testmail (it keeps 24 hours): the new bucket is empty, so they are
handled again. That's harmless until the inbox notification of step 8 exists. A second
invoke prints `"saved": 0`.

---

## 6. The schedule (every minute), created switched off

```bash
cat > $WORK/scheduler-trust.json <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow",
  "Principal": {"Service": "scheduler.amazonaws.com"}, "Action": "sts:AssumeRole",
  "Condition": {"StringEquals": {"aws:SourceAccount": "$ACCOUNT"}}}]}
EOF

cat > $WORK/scheduler-invoke.json <<EOF
{"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "lambda:InvokeFunction",
  "Resource": ["arn:aws:lambda:${AWS_REGION}:${ACCOUNT}:function:$P-testmail-collector",
               "arn:aws:lambda:${AWS_REGION}:${ACCOUNT}:function:$P-testmail-collector:*"]}]}
EOF

aws iam create-role --role-name $P-scheduler-role \
  --assume-role-policy-document file://$WORK/scheduler-trust.json --tags Key=Project,Value=$TAG \
  --query Role.Arn
aws iam put-role-policy --role-name $P-scheduler-role \
  --policy-name $P-invoke-testmail-collector --policy-document file://$WORK/scheduler-invoke.json

SCHEDULE_TARGET="Arn=arn:aws:lambda:${AWS_REGION}:${ACCOUNT}:function:$P-testmail-collector,RoleArn=arn:aws:iam::${ACCOUNT}:role/$P-scheduler-role"
aws scheduler create-schedule --name $P-testmail-every-minute \
  --schedule-expression 'rate(1 minute)' --flexible-time-window Mode=OFF \
  --target "$SCHEDULE_TARGET" --state DISABLED
```

If `create-schedule` says "The execution role you provide must allow AWS EventBridge
Scheduler to assume the role", the new role hasn't reached Scheduler yet: run `create-schedule`
again a few seconds later.

**Switch it on / off** (Scheduler has no partial update: every setting is sent again):

```bash
for state in ENABLED; do    # or DISABLED
  aws scheduler update-schedule --name $P-testmail-every-minute \
    --schedule-expression 'rate(1 minute)' --flexible-time-window Mode=OFF \
    --target "$SCHEDULE_TARGET" --state $state
done
```

(`SCHEDULE_TARGET` is set in the block above; set it again in a new terminal.)

---

## 7. Intake side: the intake queue

The queue's own permission says "only the natalie inbox bucket, in this account, may post
here". Settings follow ADR-017: 15-minute visibility (the worker's heartbeat extends it),
dead-letter after 3 tries, 20-second long polling.

```bash
aws sqs create-queue --queue-name $P-intake-dlq --tags Project=$TAG \
  --attributes MessageRetentionPeriod=1209600 --query QueueUrl     # keep failures 14 days

python3 - "$WORK/intake-queue.json" <<EOF
import json, sys
queue = "arn:aws:sqs:${AWS_REGION}:${ACCOUNT}:$P-intake"
policy = {"Version": "2012-10-17", "Statement": [{
    "Sid": "InboxBucketSendsManifestEvents", "Effect": "Allow",
    "Principal": {"Service": "s3.amazonaws.com"}, "Action": "sqs:SendMessage", "Resource": queue,
    "Condition": {"ArnEquals": {"aws:SourceArn": "arn:aws:s3:::$P-submissions-inbox"},
                  "StringEquals": {"aws:SourceAccount": "$ACCOUNT"}}}]}
redrive = {"deadLetterTargetArn": "arn:aws:sqs:${AWS_REGION}:${ACCOUNT}:$P-intake-dlq",
           "maxReceiveCount": "3"}
json.dump({"VisibilityTimeout": "900", "ReceiveMessageWaitTimeSeconds": "20",
           "RedrivePolicy": json.dumps(redrive), "Policy": json.dumps(policy)},
          open(sys.argv[1], "w"))
EOF
aws sqs create-queue --queue-name $P-intake --tags Project=$TAG \
  --attributes file://$WORK/intake-queue.json --query QueueUrl
```

Also on the intake side: the artifacts bucket (`$P-artifacts`, created like step 1), the worker's role
(permissions listed in `docs/runbook.md`, "The task role needs …"), and running the worker
with `FLEETUW_ENV=aws`, `S3_BUCKET_PREFIX=cohort2-team-natalie-underwriting-` and
`INTAKE_QUEUE_URL` (the second `QueueUrl` printed above).

---

## 8. Connect the inbox bucket to the queue (after step 7 exists)

This is how formatted emails reach SQS: every `manifest.json` saved in the inbox makes S3 post
a short note (bucket + key) to the queue. S3 checks it may post before saving the rule, so it
fails with "Unable to validate the destination" until the intake queue exists.

```bash
aws s3api put-bucket-notification-configuration --bucket $P-submissions-inbox \
  --notification-configuration '{"QueueConfigurations": [{
    "Id": "manifest-to-intake",
    "QueueArn": "arn:aws:sqs:'$AWS_REGION':'$ACCOUNT':'$P'-intake",
    "Events": ["s3:ObjectCreated:*"],
    "Filter": {"Key": {"FilterRules": [{"Name": "suffix", "Value": "manifest.json"}]}}}]}'

aws s3api get-bucket-notification-configuration --bucket $P-submissions-inbox
```

S3 then posts one `s3:TestEvent` to the queue; the worker skips it.

**End-to-end check:** switch the schedule on (step 6), email a dummy package, and within a
few minutes the results appear:

```bash
aws s3 ls s3://$P-artifacts/extraction/ --recursive
```

---

## 9. Delete the old resources (only after steps 1–6 work)

First look at what is there; nothing below runs until you've read this:

```bash
OLD_SCHED_ROLE=$(aws scheduler get-schedule --name fleetuw-testmail-every-minute \
  --query Target.RoleArn --output text | sed 's#.*/##')
OLD_LAMBDA_ROLE=$(aws lambda get-function-configuration --function-name fleetuw-testmail-collector \
  --query Role --output text | sed 's#.*/##')
OLD_RAW_BUCKET=$(aws lambda get-function-configuration --function-name fleetuw-testmail-collector \
  --query Environment.Variables.BUCKET --output text)
echo "old raw-email bucket: $OLD_RAW_BUCKET"
for r in $OLD_SCHED_ROLE $OLD_LAMBDA_ROLE; do
  echo "== $r"
  aws iam list-attached-role-policies --role-name $r --query 'AttachedPolicies[].PolicyArn' --output text
  aws iam list-role-policies --role-name $r --query 'PolicyNames' --output text
done
aws s3 ls s3://$OLD_RAW_BUCKET --recursive --summarize | tail -2
```

Expect the scheduler role to have one `Amazon-EventBridge-Scheduler-Execution-Policy-…`
policy, and the Lambda role one `AWSLambdaBasicExecutionRole-…` policy plus the inline
`fleetuw-testmail-collector-access`. The console made those policies for these roles only, so
they are deleted with them.

Optional: keep the old emails as records in the new bucket (metadata is copied too):

```bash
aws s3 sync s3://${OLD_RAW_BUCKET:?run the look-first block above} s3://$P-raw-email
```

Then delete, in this order, **in the same terminal** (the block above sets the `OLD_…` names;
each command below refuses to run without them):

```bash
delete_role() {   # detach and delete its policies (AWS-owned ones are only detached), then the role
  local role=$1 arn name
  for arn in $(aws iam list-attached-role-policies --role-name $role --query 'AttachedPolicies[].PolicyArn' --output text); do
    aws iam detach-role-policy --role-name $role --policy-arn $arn
    case $arn in arn:aws:iam::aws:*) ;; *) aws iam delete-policy --policy-arn $arn ;; esac
  done
  for name in $(aws iam list-role-policies --role-name $role --query 'PolicyNames' --output text); do
    aws iam delete-role-policy --role-name $role --policy-name $name
  done
  aws iam delete-role --role-name $role
}

# 1. Schedule, and its role
aws scheduler delete-schedule --name fleetuw-testmail-every-minute
delete_role ${OLD_SCHED_ROLE:?run the look-first block above}

# 2. Lambda, its role, its logs
aws lambda delete-function --function-name fleetuw-testmail-collector
delete_role ${OLD_LAMBDA_ROLE:?run the look-first block above}
aws logs delete-log-group --log-group-name /aws/lambda/fleetuw-testmail-collector

# 3. Old parameters (the new ones were copied from them in step 2)
aws ssm delete-parameters --names /fleetuw/testmail/apikey /fleetuw/testmail/namespace

# 4. Old raw-email bucket: --force deletes every email in it first, permanently
aws s3 rb s3://${OLD_RAW_BUCKET:?run the look-first block above} --force
```

Check nothing old is left: Resource Groups → Tag Editor, us-east-1, tag `Project`, or

```bash
aws resourcegroupstaggingapi get-resources --tag-filters Key=Project --query 'ResourceTagMappingList[].ResourceARN'
```
