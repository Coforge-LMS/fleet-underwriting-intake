"""The Python constants are the source of truth; the init scripts must agree with them."""

import re

import yaml

from fleetuw.config import infra
from tests.support.paths import ROOT


def test_minio_init_script_creates_exactly_the_buckets() -> None:
    script = (ROOT / "infra/minio/init.sh").read_text()
    line = next(ln for ln in script.splitlines() if ln.startswith("for bucket in "))
    assert line.removeprefix("for bucket in ").removesuffix("; do").split() == list(infra.BUCKETS)
    assert infra.INBOX_TRIGGER_SUFFIX in script


def test_the_aws_stack_uses_the_buckets_trigger_and_model_of_the_code() -> None:
    template = (ROOT / "infra/aws/fleetuw.yaml").read_text()
    assert f'BucketName: !Sub "${{BucketPrefix}}{infra.INBOX_BUCKET}"' in template
    assert f'BucketName: !Sub "${{BucketPrefix}}{infra.ARTIFACTS_BUCKET}"' in template
    assert f"Value: {infra.INBOX_TRIGGER_SUFFIX}" in template
    # The task role may invoke only this model, so it must be the one intake calls.
    models = yaml.safe_load((ROOT / "config/models/aws.yaml").read_text())
    deployments = {t["deployment"] for t in models["tiers"].values()}
    stack_model = re.search(r"^\s+Id: (\S+)", template, re.M)
    assert stack_model is not None
    assert deployments == {f"bedrock/{stack_model.group(1)}"}


def test_the_aws_stack_gives_the_collector_what_its_code_reads() -> None:
    code = (ROOT / "infra/testmail-collector/lambda_function.py").read_text()
    template = (ROOT / "infra/aws/fleetuw.yaml").read_text()
    script = (ROOT / "infra/aws/fleetuw-aws.sh").read_text()
    read = set(re.findall(r'os\.environ(?:\.get\(|\[)"(\w+)"', code))
    block = template.split("      Environment:\n        Variables:\n", 1)[1]
    given = set(re.findall(r"^ {10}(\w+):", block.split("\n\n", 1)[0], re.M))
    assert read <= given, f"the collector reads {read - given}, which the stack does not set"
    assert "PARAM_PREFIX: !Ref TestmailParameterPath" in template
    # `up` warns about missing settings: it must check exactly the ones the code reads.
    checked = re.search(r'^TESTMAIL_SETTINGS="([^"]+)"', script, re.M)
    assert checked is not None
    assert set(checked.group(1).split()) == set(re.findall(r'param\("([\w-]+)"', code))
    assert "Handler: index.lambda_handler" in template
    assert "def lambda_handler(" in code
