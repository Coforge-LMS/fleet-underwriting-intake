"""testmail.app → S3 → intake: the cloud demo's email front door.

EventBridge Scheduler runs this Lambda every minute. It lists the namespace's emails (every
tag) from testmail's JSON API and, for each one not yet in the raw-email bucket:

1. unpacks its PDF and ``.xlsx`` attachments into ``{INBOX_BUCKET}/{SID}/``, with the email
   itself as ``email.eml``;
2. writes ``{SID}/manifest.json`` last: that PUT starts intake (S3 event → SQS → worker);
3. saves the raw email to the raw-email bucket at ``{YYYY-MM-DD}/{testmail id}.eml``.

The raw email goes last because its presence marks an email done: a run that fails part way
is redone by the next one. An email gets no package (it is saved, with the reason in its
``outcome`` metadata) when its sender is not allowed, or when it has no PDF (intake would
have nothing to read).

Allowed senders: the comma-separated ``allowed-senders`` parameter. An entry is an exact
address (``ana@broker.com``) or a domain (``broker.com``) for everyone at it; never list a
shared domain like ``gmail.com``. The From address is also checked against testmail's own
stamp, the topmost ``Authentication-Results`` header (``inbox.testmail.app; spf=pass
smtp.mailfrom=gmail.com``): testmail checks SPF only (no DKIM, no DMARC), so the SPF-passing
domain must be the From address's domain, or the From line may be forged.

- The free plan keeps emails for one day, so each run looks back 24 hours.
- Each email's ``downloadUrl`` works without the API key: it is never logged.
- Every object carries its sha256 as metadata, as ``S3ObjectStore`` writes it; the raw email
  also carries testmail's SPF and DKIM verdicts.

Settings (environment): ``BUCKET`` (raw email), ``INBOX_BUCKET`` (the real, prefixed inbox
name, e.g. ``nk-fleetuw-submissions-inbox``), and ``PARAM_PREFIX`` (default
``/fleetuw/testmail/``), under which Parameter Store holds ``apikey`` (SecureString),
``namespace`` and ``allowed-senders``. Run it with reserved concurrency 1: submission ids
are allocated by listing.
"""

import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from email import policy
from email.message import Message
from email.parser import BytesParser
from email.utils import getaddresses
from typing import Any

from botocore.exceptions import ClientError

API = "https://api.testmail.app/api/json"
PAGE_SIZE = 100  # the API's maximum ``limit``
LOOKBACK_MS = 24 * 60 * 60 * 1000  # the free plan's retention
TIMEOUT_S = 20

PDF = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EML = "message/rfc822"
# Extension → (manifest kind, content type). Intake reads only these; openpyxl only .xlsx.
ACCEPTED = {".pdf": ("pdf", PDF), ".xlsx": ("spreadsheet", XLSX)}
EMAIL_NAME = "email.eml"
MANIFEST_NAME = "manifest.json"
UNKNOWN = "UNKNOWN"
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")  # the manifest's file-name pattern, inverted
_SID_KEY = re.compile(r"^SUB-\d{4}-(\d{4})/")
TESTMAIL_SERVER = "inbox.testmail.app"
_SPF_PASS = re.compile(r"\bspf=pass\s+smtp\.mailfrom=(?:[^@\s;]*@)?([^\s;]+)", re.IGNORECASE)

FetchJson = Callable[[str], dict[str, Any]]
FetchBytes = Callable[[str], bytes]
Files = dict[str, tuple[bytes, str, str]]  # name → (data, kind, content type)


def _https_get(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError("refusing a non-https URL")
    with urllib.request.urlopen(url, timeout=TIMEOUT_S) as resp:  # noqa: S310 (https checked)
        body: bytes = resp.read()
        return body


def _get_json(url: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(_https_get(url))
    return data


def list_emails(
    apikey: str, namespace: str, since_ms: int, fetch: FetchJson = _get_json
) -> list[dict[str, Any]]:
    """Every email in ``namespace`` received at or after ``since_ms``, all pages."""
    emails: list[dict[str, Any]] = []
    while True:
        query = urllib.parse.urlencode(
            {
                "apikey": apikey,
                "namespace": namespace,
                "timestamp_from": since_ms,
                "limit": PAGE_SIZE,
                "offset": len(emails),
            }
        )
        page = fetch(f"{API}?{query}")
        if page.get("result") != "success":
            raise RuntimeError(f"testmail API: {page.get('message')}")
        batch = page.get("emails") or []
        emails.extend(batch)
        if len(batch) < PAGE_SIZE:
            return emails


def object_key(email: dict[str, Any]) -> str:
    """``{YYYY-MM-DD}/{id}.eml``, dated by when testmail received it (UTC)."""
    day = datetime.fromtimestamp(email["timestamp"] / 1000, tz=UTC).date().isoformat()
    return f"{day}/{email['id']}.eml"


def _exists(s3: Any, bucket: str, key: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise  # e.g. 403: a missing permission must fail loudly, not look like "not saved"
    return True


def _put(
    s3: Any, bucket: str, key: str, data: bytes, ctype: str, meta: dict[str, str] | None = None
) -> None:
    sha = hashlib.sha256(data).hexdigest()
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=data,
        ContentType=ctype,
        Metadata={"sha256": sha, **(meta or {})},
    )


def attachments(msg: Message) -> Files:
    """The PDF and .xlsx attachments, at safe, unique names. ``walk`` also finds the ones in
    a forwarded email (a ``message/rfc822`` part)."""
    files: Files = {}
    for part in msg.walk():
        # basename only, both separators: never trust paths in emails
        filename = os.path.basename((part.get_filename() or "").replace("\\", "/"))
        stem, ext = os.path.splitext(filename)
        accepted = ACCEPTED.get(ext.lower())
        data = part.get_payload(decode=True) if accepted else None
        if accepted is None or not isinstance(data, bytes):
            continue
        stem = _UNSAFE.sub("_", stem).strip("_.") or "attachment"
        name, n = f"{stem}{ext.lower()}", 2
        while name in files:
            name, n = f"{stem}-{n}{ext.lower()}", n + 1
        files[name] = (data, *accepted)
    return files


def sender(msg: Message) -> str | None:
    """The email's one From address, lower-cased; None when there is none or several."""
    found = getaddresses([str(h) for h in msg.get_all("from") or []])
    if len(found) != 1 or "@" not in found[0][1]:
        return None
    return found[0][1].lower()


def allowed(address: str, senders: frozenset[str]) -> bool:
    return address in senders or address.rsplit("@", 1)[1] in senders


def spf_domain(msg: Message) -> str | None:
    """The domain testmail's server proved sent the email (SPF pass), or None.

    Only the topmost ``Authentication-Results`` counts: testmail adds its stamp above every
    header, so any lower one came with the email and could be forged.
    """
    stamps = msg.get_all("authentication-results") or []
    server, _, results = str(stamps[0]).partition(";") if stamps else ("", "", "")
    if server.split()[:1] != [TESTMAIL_SERVER]:
        return None
    found = _SPF_PASS.search(results)
    return found[1].lower() if found else None


def parse_senders(value: str) -> frozenset[str]:
    return frozenset(e.strip().lower() for e in value.split(",") if e.strip())


def next_submission_id(s3: Any, bucket: str, year: int) -> str:
    """``SUB-{year}-NNNN``, one past the highest folder of that year in the inbox."""
    # shortcut: lists every key of the year and assumes one run at a time (reserved
    # concurrency 1); move to an atomic counter if the inbox grows or runs overlap.
    prefix = f"SUB-{year}-"
    taken = [0]
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        taken += [int(m[1]) for o in page.get("Contents", []) if (m := _SID_KEY.match(o["Key"]))]
    if max(taken) >= 9999:
        raise RuntimeError(f"no submission ids left for {year}")
    return f"{prefix}{max(taken) + 1:04d}"


def manifest(sid: str, insured_name: str, received_at: datetime, files: Files) -> bytes:
    """The cover sheet ``SubmissionManifest`` validates. The email gives no broker code, and
    intake reads the real insured name from the ACORD forms."""
    return json.dumps(
        {
            "schema_version": "1",
            "submission_id": sid,
            "broker_code": UNKNOWN,
            "insured_name": insured_name,
            "received_at": received_at.isoformat(),
            "files": [
                {
                    "name": name,
                    "kind": kind,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                    "content_type": ctype,
                }
                for name, (data, kind, ctype) in sorted(files.items())
            ],
        },
        indent=2,
    ).encode()


def submit(
    s3: Any, inbox: str, raw: bytes, received_ms: int, senders: frozenset[str]
) -> tuple[str | None, str]:
    """Write the email's package to the inbox, manifest last: ``(sid, "submitted")``, or
    ``(None, why not)``."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    address = sender(msg)
    if address is None or not allowed(address, senders):
        return None, "rejected-sender"
    # shortcut: exact domain match (strict alignment); a broker whose mail servers send as a
    # subdomain (bounce.broker.com) fails, so compare registered domains if that happens.
    if spf_domain(msg) != address.rsplit("@", 1)[1]:
        return None, "unverified-sender"
    files = attachments(msg)
    if not any(kind == "pdf" for _, kind, _ in files.values()):
        return None, "no-pdf"
    files[EMAIL_NAME] = (raw, "email", EML)
    received_at = datetime.fromtimestamp(received_ms / 1000, tz=UTC)
    sid = next_submission_id(s3, inbox, received_at.year)
    for name, (data, _, ctype) in files.items():
        _put(s3, inbox, f"{sid}/{name}", data, ctype)
    insured = str(msg["subject"] or "").strip() or UNKNOWN
    _put(
        s3,
        inbox,
        f"{sid}/{MANIFEST_NAME}",
        manifest(sid, insured, received_at, files),
        "application/json",
    )
    return sid, "submitted"


def collect(
    *,
    s3: Any,
    bucket: str,
    inbox: str,
    apikey: str,
    namespace: str,
    senders: frozenset[str],
    now_ms: int,
    fetch_json: FetchJson = _get_json,
    fetch_bytes: FetchBytes = _https_get,
) -> dict[str, int]:
    """Submit and save every recent email not yet in ``bucket``; returns the counts."""
    emails = list_emails(apikey, namespace, now_ms - LOOKBACK_MS, fetch_json)
    saved = submitted = 0
    for email in emails:
        key = object_key(email)
        if _exists(s3, bucket, key):
            continue
        raw = fetch_bytes(email["downloadUrl"])
        sid, outcome = submit(s3, inbox, raw, email["timestamp"], senders)
        meta = {
            "testmail-id": str(email["id"]),
            "spf": str(email.get("SPF", "")),
            "dkim": str(email.get("dkim", "")),
            "submission-id": sid or "",
            "outcome": outcome,
        }
        _put(s3, bucket, key, raw, EML, meta)  # last: marks the email done
        saved += 1
        submitted += sid is not None
        print(
            json.dumps({"saved": key, "bytes": len(raw), "outcome": outcome, "submission_id": sid})
        )
    return {"listed": len(emails), "saved": saved, "submitted": submitted}


def lambda_handler(event: object, context: object) -> dict[str, int]:
    import boto3  # in the Lambda runtime

    prefix = os.environ.get("PARAM_PREFIX", "/fleetuw/testmail/")
    ssm = boto3.client("ssm")

    def param(name: str, *, secret: bool = False) -> str:
        found = ssm.get_parameter(Name=prefix + name, WithDecryption=secret)
        return str(found["Parameter"]["Value"])

    result = collect(
        s3=boto3.client("s3"),
        bucket=os.environ["BUCKET"],
        inbox=os.environ["INBOX_BUCKET"],
        apikey=param("apikey", secret=True),
        namespace=param("namespace"),
        senders=parse_senders(param("allowed-senders")),
        now_ms=int(time.time() * 1000),
    )
    print(json.dumps(result))
    return result
