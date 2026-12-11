"""The testmail collector Lambda (infra/testmail-collector), over the in-memory S3 stand-in.

The Lambda ships as one standalone file (stdlib + boto3), so it is loaded by path. The
package it writes is read back through ``S3ObjectStore`` and ``intake_input``: what the
intake worker would do with the manifest's S3 event.
"""

import importlib.util
from datetime import UTC, datetime
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as default_policy
from pathlib import Path
from typing import Any

import pytest

from fleetuw.adapters.storage.s3_boto import S3ObjectStore
from fleetuw.agents.intake import intake_input
from fleetuw.contracts.manifest import SubmissionManifest
from tests.support.aws import FakeS3Client, client_error

_PATH = Path(__file__).resolve().parents[2] / "infra/testmail-collector/lambda_function.py"
_SPEC = importlib.util.spec_from_file_location("testmail_collector", _PATH)
assert _SPEC is not None
assert _SPEC.loader is not None
collector = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(collector)

PREFIX = "nk-fleetuw-"
RAW = "fleetuw-raw-email"
INBOX = PREFIX + "submissions-inbox"
NOW_MS = int(datetime(2026, 12, 11, 10, tzinfo=UTC).timestamp() * 1000)
RAW_KEY = "2026-12-11/e1.eml"
PDF = b"%PDF-1.4 dummy acord"
XLSX = b"PK dummy workbook"
XLSX_TYPE = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
SENDERS = frozenset({"broker@example.com"})


def _email(
    *files: tuple[str, bytes, tuple[str, str]],
    subject: str = "Acme Haulage",
    sender: str = "broker@example.com",
    stamp: str = "inbox.testmail.app; spf=pass smtp.mailfrom=example.com",
) -> bytes:
    msg = EmailMessage()
    msg["Authentication-Results"] = stamp  # testmail's, first: it prepends it
    msg["From"] = sender
    msg["Subject"] = subject
    msg.set_content("Please quote.")
    for name, data, (maintype, subtype) in files:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg.as_bytes()


BROKER_EMAIL = _email(
    ("ACORD 125 (1).pdf", PDF, ("application", "pdf")),
    ("drivers.xlsx", XLSX, XLSX_TYPE),
    ("logo.png", b"png", ("image", "png")),
)
NO_PDF_EMAIL = _email(("drivers.xlsx", XLSX, XLSX_TYPE))
STRANGER_EMAIL = _email(("a.pdf", PDF, ("application", "pdf")), sender="stranger@evil.example")
# The stdlib parser raises IndexError on this From header.
GARBLED_EMAIL = b'From: "\nSubject: x\n\nhi'
# A listed From address, but SPF proves only that evil.example's servers sent it.
SPOOFED_EMAIL = _email(
    ("a.pdf", PDF, ("application", "pdf")),
    stamp="inbox.testmail.app; spf=pass smtp.mailfrom=evil.example",
)


def _run(client: FakeS3Client, *raws: bytes | None) -> dict[str, int]:
    """One testmail email per ``raws`` entry (ids e1, e2, …); None: its download fails."""
    by_url = {f"https://dl/e{i}": raw for i, raw in enumerate(raws, start=1)}

    def fetch_json(url: str) -> dict[str, Any]:
        emails = [
            {"id": u.rsplit("/", 1)[1], "timestamp": NOW_MS, "downloadUrl": u} for u in by_url
        ]
        return {"result": "success", "emails": emails}

    def fetch_bytes(url: str) -> bytes:
        raw = by_url[url]
        if raw is None:
            raise TimeoutError("The read operation timed out")
        return raw

    result: dict[str, int] = collector.collect(
        s3=client,
        bucket=RAW,
        inbox=INBOX,
        apikey="key",
        namespace="ns",
        senders=SENDERS,
        now_ms=NOW_MS,
        fetch_json=fetch_json,
        fetch_bytes=fetch_bytes,
    )
    return result


def _inbox_keys(client: FakeS3Client) -> list[str]:
    return [k for b, k in client.objects if b == INBOX]


def _manifest(client: FakeS3Client, sid: str = "SUB-2026-5001") -> SubmissionManifest:
    body = client.objects[(INBOX, f"{sid}/manifest.json")]["Body"]
    return SubmissionManifest.model_validate_json(body)


@pytest.fixture
def client() -> FakeS3Client:
    return FakeS3Client({RAW, INBOX})


# ---------- package ----------
def test_collect_unpacks_pdf_and_xlsx_at_safe_names_and_skips_other_attachments(
    client: FakeS3Client,
) -> None:
    _run(client, BROKER_EMAIL)

    assert set(_inbox_keys(client)) == {
        "SUB-2026-5001/ACORD_125_1.pdf",
        "SUB-2026-5001/drivers.xlsx",
        "SUB-2026-5001/email.eml",
        "SUB-2026-5001/manifest.json",
    }


def test_collect_writes_the_manifest_after_every_package_file(client: FakeS3Client) -> None:
    _run(client, BROKER_EMAIL)

    assert _inbox_keys(client)[-1] == "SUB-2026-5001/manifest.json"


def test_collect_saves_the_raw_email_before_the_manifest(client: FakeS3Client) -> None:
    _run(client, BROKER_EMAIL)
    order = list(client.objects)

    assert order.index((RAW, RAW_KEY)) < order.index((INBOX, "SUB-2026-5001/manifest.json"))


def test_collect_manifest_put_failure_is_not_resubmitted_under_a_new_id(
    client: FakeS3Client,
) -> None:
    real_put = client.put_object

    def put_object(**kw: Any) -> dict[str, Any]:
        if kw["Key"].endswith("manifest.json"):
            raise client_error("SlowDown", "PutObject")
        return real_put(**kw)

    client.put_object = put_object  # type: ignore[method-assign]
    _run(client, BROKER_EMAIL)

    _run(client, BROKER_EMAIL)

    assert [k for k in _inbox_keys(client) if not k.startswith("SUB-2026-5001/")] == []


async def test_collect_package_is_accepted_by_intake_input(client: FakeS3Client) -> None:
    _run(client, BROKER_EMAIL)
    store = S3ObjectStore(client=client, bucket_prefix=PREFIX)

    inp = await intake_input(store, "SUB-2026-5001/manifest.json")

    assert inp.submission_id == "SUB-2026-5001"


async def test_collect_manifest_sha256_matches_the_stored_pdf(client: FakeS3Client) -> None:
    _run(client, BROKER_EMAIL)
    store = S3ObjectStore(client=client, bucket_prefix=PREFIX)
    listed = {f.name: f.sha256 for f in _manifest(client).files}

    stored = await store.stat("submissions-inbox", "SUB-2026-5001/ACORD_125_1.pdf")

    assert (stored.sha256 if stored else None) == listed["ACORD_125_1.pdf"]


def test_collect_manifest_takes_the_insured_name_from_the_subject(client: FakeS3Client) -> None:
    _run(client, BROKER_EMAIL)

    assert _manifest(client).insured_name == "Acme Haulage"


# ---------- submission ids ----------
def test_collect_numbers_after_the_highest_submission_of_the_year(client: FakeS3Client) -> None:
    client.objects[(INBOX, "SUB-2026-5007/manifest.json")] = {"Body": b"{}", "Metadata": {}}

    _run(client, BROKER_EMAIL)

    assert (INBOX, "SUB-2026-5008/manifest.json") in client.objects


def test_collect_numbers_above_the_seed_packages(client: FakeS3Client) -> None:
    client.objects[(INBOX, "SUB-2026-0101/manifest.json")] = {"Body": b"{}", "Metadata": {}}

    _run(client, BROKER_EMAIL)

    assert (INBOX, "SUB-2026-5001/manifest.json") in client.objects


# ---------- emails that make no package ----------
def test_collect_email_without_a_pdf_writes_nothing_to_the_inbox(client: FakeS3Client) -> None:
    _run(client, NO_PDF_EMAIL)

    assert _inbox_keys(client) == []


def test_collect_email_without_a_pdf_is_still_marked_saved(client: FakeS3Client) -> None:
    _run(client, NO_PDF_EMAIL)

    assert (RAW, RAW_KEY) in client.objects


def test_collect_second_run_submits_nothing(client: FakeS3Client) -> None:
    _run(client, BROKER_EMAIL)

    result = _run(client, BROKER_EMAIL)

    assert result == {"listed": 1, "saved": 0, "submitted": 0, "failed": 0}


# ---------- one bad email doesn't stop the others ----------
def test_collect_garbled_email_is_saved_as_unreadable(client: FakeS3Client) -> None:
    _run(client, GARBLED_EMAIL)

    assert client.objects[(RAW, RAW_KEY)]["Metadata"]["outcome"] == "unreadable"


def test_collect_garbled_email_does_not_stop_the_next_one(client: FakeS3Client) -> None:
    _run(client, GARBLED_EMAIL, BROKER_EMAIL)

    assert (INBOX, "SUB-2026-5001/manifest.json") in client.objects


def test_collect_failed_download_does_not_stop_the_next_one(client: FakeS3Client) -> None:
    _run(client, None, BROKER_EMAIL)

    assert (INBOX, "SUB-2026-5001/manifest.json") in client.objects


def test_collect_failed_download_is_left_for_the_next_run(client: FakeS3Client) -> None:
    _run(client, None)

    assert (RAW, RAW_KEY) not in client.objects


def test_collect_counts_a_failed_download(client: FakeS3Client) -> None:
    result = _run(client, None, BROKER_EMAIL)

    assert result == {"listed": 2, "saved": 1, "submitted": 1, "failed": 1}


# ---------- sender check ----------
def test_collect_email_from_an_unlisted_sender_writes_nothing_to_the_inbox(
    client: FakeS3Client,
) -> None:
    _run(client, STRANGER_EMAIL)

    assert _inbox_keys(client) == []


def test_collect_email_from_an_unlisted_sender_is_saved_as_rejected(client: FakeS3Client) -> None:
    _run(client, STRANGER_EMAIL)

    assert client.objects[(RAW, RAW_KEY)]["Metadata"]["outcome"] == "rejected-sender"


def test_collect_spoofed_from_address_writes_nothing_to_the_inbox(client: FakeS3Client) -> None:
    _run(client, SPOOFED_EMAIL)

    assert _inbox_keys(client) == []


def test_collect_spoofed_from_address_is_saved_as_unverified(client: FakeS3Client) -> None:
    _run(client, SPOOFED_EMAIL)

    assert client.objects[(RAW, RAW_KEY)]["Metadata"]["outcome"] == "unverified-sender"


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (
            "Authentication-Results: inbox.testmail.app; spf=pass smtp.mailfrom=gmail.com",
            "gmail.com",
        ),
        (
            "Authentication-Results: inbox.testmail.app; spf=pass smtp.mailfrom=a@Broker.com",
            "broker.com",
        ),
        (
            "Authentication-Results: inbox.testmail.app; spf=pass (sender IP is 1.2.3.4) "
            "smtp.mailfrom=broker.com",
            "broker.com",
        ),
        ("Authentication-Results: inbox.testmail.app; spf=fail smtp.mailfrom=gmail.com", None),
        ("Authentication-Results: mx.evil.example; spf=pass smtp.mailfrom=broker.com", None),
        (
            "Authentication-Results: inbox.testmail.app; spf=softfail smtp.mailfrom=evil.example\n"
            "Authentication-Results: inbox.testmail.app; spf=pass smtp.mailfrom=broker.com",
            None,
        ),
        ("Subject: no stamp", None),
    ],
    ids=[
        "gmail",
        "address-form",
        "with-comment",
        "spf-fail",
        "other-server",
        "forged-lower-stamp",
        "no-stamp",
    ],
)
def test_spf_domain_trusts_only_testmails_topmost_stamp(headers: str, expected: str | None) -> None:
    msg = BytesParser(policy=default_policy).parsebytes(f"{headers}\n\nhi".encode())

    assert collector.spf_domain(msg) == expected


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("ana@broker.com", True),
        ("bob@agency.com", True),
        ("eve@other.com", False),
        ("eve@mail.agency.com", False),
        ("eve@notagency.com", False),
    ],
    ids=["listed-address", "listed-domain", "unlisted", "subdomain", "lookalike-domain"],
)
def test_allowed_matches_exact_addresses_and_whole_domains(address: str, expected: bool) -> None:
    senders = collector.parse_senders(" Ana@Broker.com , agency.com,")

    assert collector.allowed(address, senders) is expected


@pytest.mark.parametrize(
    ("from_header", "expected"),
    [
        ("Ana <Ana@Broker.com>", "ana@broker.com"),
        ("a@x.com, b@y.com", None),
        ("not an address", None),
    ],
    ids=["named", "two-addresses", "no-address"],
)
def test_sender_is_the_one_from_address(from_header: str, expected: str | None) -> None:
    msg = BytesParser(policy=default_policy).parsebytes(f"From: {from_header}\n\nhi".encode())

    assert collector.sender(msg) == expected


# ---------- attachment names ----------
@pytest.mark.parametrize(
    ("filenames", "expected"),
    [
        (["a.pdf", "a.pdf", "a.pdf"], ["a-2.pdf", "a-3.pdf", "a.pdf"]),
        (["../../etc/x.PDF"], ["x.pdf"]),
        (["C:\\docs\\y.pdf"], ["y.pdf"]),
        (["#.pdf"], ["attachment.pdf"]),
        (["report.docx"], []),
        (["x" * 300 + ".pdf"], ["x" * 100 + ".pdf"]),
    ],
    ids=["duplicates", "unix-path", "windows-path", "no-safe-stem", "unsupported-type", "long"],
)
def test_attachments_names_are_safe_and_unique(filenames: list[str], expected: list[str]) -> None:
    raw = _email(*[(n, PDF, ("application", "pdf")) for n in filenames])
    msg = BytesParser(policy=default_policy).parsebytes(raw)

    assert sorted(collector.attachments(msg)) == expected
