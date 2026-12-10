"""``contracts.s3_events``: one model for S3 and MinIO bucket notifications (same format)."""

import json

import pytest
from pydantic import ValidationError

from fleetuw.contracts.s3_events import S3Event, manifest_keys

INBOX = "nk-fleetuw-submissions-inbox"

# A real S3 notification body as SQS delivers it, trimmed to the fields S3 always sends.
S3_PUT = {
    "Records": [
        {
            "eventVersion": "2.1",
            "eventSource": "aws:s3",
            "awsRegion": "us-east-1",
            "eventTime": "2026-12-10T15:42:07.123Z",
            "eventName": "ObjectCreated:Put",
            "s3": {
                "s3SchemaVersion": "1.0",
                "configurationId": "intake",
                "bucket": {"name": INBOX, "arn": f"arn:aws:s3:::{INBOX}"},
                "object": {"key": "SUB-2026-0002/manifest.json", "size": 812},
            },
        }
    ]
}

# What S3 sends once when the notification is saved: no Records at all.
S3_TEST_EVENT = {
    "Service": "Amazon S3",
    "Event": "s3:TestEvent",
    "Time": "2026-12-10T15:40:00.000Z",
    "Bucket": INBOX,
    "RequestId": "5582815E1AEA5ADF",
    "HostId": "8cLeGAmw098X5cv4Zkwcmo8vvZa3eH3eKxsPzbB9wrR+YstdA6Knx4Ip8EXAMPLE",
}


def test_an_s3_notification_gives_its_manifest_key() -> None:
    event = S3Event.model_validate_json(json.dumps(S3_PUT))
    assert manifest_keys(event, INBOX) == ["SUB-2026-0002/manifest.json"]


def test_a_minio_notification_reads_with_the_same_model() -> None:
    minio = {
        "EventName": "s3:ObjectCreated:Put",
        "Records": [{"s3": {"bucket": {"name": "submissions-inbox"},
                            "object": {"key": "SUB-2026-0001%2Fmanifest.json"}}}],
    }  # fmt: skip
    event = S3Event.model_validate(minio)
    assert manifest_keys(event, "submissions-inbox") == ["SUB-2026-0001/manifest.json"]


def test_keys_are_url_decoded() -> None:
    # S3 URL-encodes keys in notifications: a space arrives as "+".
    record = {
        "s3": {"bucket": {"name": INBOX}, "object": {"key": "SUB-2026-0002/new+manifest.json"}}
    }
    event = S3Event.model_validate({"Records": [record]})
    assert manifest_keys(event, INBOX) == ["SUB-2026-0002/new manifest.json"]


def test_other_buckets_and_other_keys_are_left_out() -> None:
    records = [
        {"s3": {"bucket": {"name": INBOX}, "object": {"key": "SUB-2026-0002/acord125.pdf"}}},
        {"s3": {"bucket": {"name": "nk-fleetuw-artifacts"}, "object": {"key": "x/manifest.json"}}},
    ]
    event = S3Event.model_validate({"Records": records})
    assert manifest_keys(event, INBOX) == []


def test_the_s3_test_event_has_no_manifest_keys() -> None:
    event = S3Event.model_validate(S3_TEST_EVENT)
    assert event.Records == []
    assert event.is_test_event
    assert manifest_keys(event, INBOX) == []


def test_a_body_that_is_not_an_event_is_refused() -> None:
    with pytest.raises(ValidationError):
        S3Event.model_validate_json("not json")
