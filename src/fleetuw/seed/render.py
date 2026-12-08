"""Non-ACORD documents of a broker package: loss runs (PDF), the cover email (eml), manifest.

Loss runs are evidence only (intake lists them and skips them), so they are simple tabular
PDFs. Everything here is byte-deterministic.
"""

import hashlib
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime

import pymupdf

from fleetuw.contracts.manifest import FileKind, ManifestFile, SubmissionManifest
from fleetuw.domain.loss import LossPeriod
from fleetuw.domain.parties import Insured

PDF = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EML = "message/rfc822"
_KINDS = {PDF: FileKind.PDF, XLSX: FileKind.SPREADSHEET, EML: FileKind.EMAIL}
UW_INBOX = "submissions@acme-commercial.example"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _money(v: Decimal) -> str:
    return f"${v:,.2f}"


def render_loss_run(
    carrier: str, insured: Insured, periods: Sequence[LossPeriod], valued_as_of: date
) -> bytes:
    """A one-page loss run from ``carrier`` for ``insured`` (synthetic, labelled as such)."""
    doc = pymupdf.open()
    page = doc.new_page(width=792, height=612)  # landscape letter
    y = 48.0

    def line(text: str, *, size: float = 9, font: str = "helv", x: float = 40) -> None:
        nonlocal y
        page.insert_text((x, y), text, fontsize=size, fontname=font)
        y += size + 6

    line(f"{carrier.upper()}", size=14, font="hebo")
    line("COMMERCIAL AUTO LOSS RUN REPORT", size=11, font="hebo")
    line("Synthetic data generated for the Fleet Underwriting Copilot demo.", size=7)
    y += 6
    line(f"Named insured: {insured.legal_name}")
    line(f"FEIN: {insured.fein or '-'}    USDOT: {insured.usdot_number or '-'}")
    line(f"Valued as of: {valued_as_of.strftime('%m/%d/%Y')}")
    y += 8
    cols = (40, 180, 230, 330, 380, 470, 560, 650, 720)
    headers = (
        "Policy term",
        "PUs",
        "Earned premium",
        "Claims",
        "Paid",
        "Outstanding",
        "Incurred",
        "Loss ratio",
    )
    for x, h in zip(cols, headers, strict=False):
        page.insert_text((x, y), h, fontsize=8, fontname="hebo")
    y += 14
    totals: dict[str, Decimal] = {"premium": Decimal(0), "paid": Decimal(0), "out": Decimal(0)}
    claims = 0
    for p in sorted(periods, key=lambda p: p.policy_effective, reverse=True):
        lr = p.loss_ratio
        cells = (
            f"{p.policy_effective:%m/%d/%Y} - {p.policy_expiration:%m/%d/%Y}",
            str(p.power_units),
            _money(p.earned_premium),
            str(p.claim_count),
            _money(p.paid),
            _money(p.outstanding),
            _money(p.incurred),
            "-" if lr is None else f"{lr * 100:.1f}%",
        )
        for x, c in zip(cols, cells, strict=False):
            page.insert_text((x, y), c, fontsize=8, fontname="cour")
        y += 13
        totals["premium"] += p.earned_premium
        totals["paid"] += p.paid
        totals["out"] += p.outstanding
        claims += p.claim_count
    y += 4
    incurred = totals["paid"] + totals["out"]
    lr_total = f"{incurred / totals['premium'] * 100:.1f}%" if totals["premium"] else "-"
    cells = ("TOTAL", "", _money(totals["premium"]), str(claims), _money(totals["paid"]),
             _money(totals["out"]), _money(incurred), lr_total)  # fmt: skip
    for x, c in zip(cols, cells, strict=False):
        page.insert_text((x, y), c, fontsize=8, fontname="hebo")
    doc.set_metadata({})
    data = bytes(doc.tobytes(garbage=3, deflate=True, no_new_id=True))
    doc.close()
    return data


def render_email(
    *,
    submission_id: str,
    sender_name: str,
    sender_email: str,
    insured_name: str,
    effective: date,
    received_at: datetime,
    attachments: Sequence[str],
) -> bytes:
    """The broker's cover email (text only; the attachments are the package's other files)."""
    msg = EmailMessage(policy=SMTP)
    msg["From"] = f"{sender_name} <{sender_email}>"
    msg["To"] = f"Acme Commercial Underwriting <{UW_INBOX}>"
    msg["Subject"] = f"New submission: {insured_name} - Commercial Auto eff. {effective:%m/%d/%Y}"
    msg["Date"] = format_datetime(received_at)
    domain = sender_email.split("@", 1)[1]
    msg["Message-ID"] = f"<{submission_id.lower()}@{domain}>"
    msg["X-Submission-Id"] = submission_id
    body = [
        "Hello Acme underwriting team,",
        "",
        f"Please find attached a new commercial auto submission for {insured_name},",
        f"requesting a quote effective {effective:%m/%d/%Y}.",
        "",
        "Attached:",
        *(f"  - {name}" for name in attachments),
        "",
        "Let me know if you need anything else.",
        "",
        sender_name,
    ]
    msg.set_content("\n".join(body))
    return msg.as_bytes()


def build_manifest(
    *,
    submission_id: str,
    broker_code: str,
    insured_name: str,
    received_at: datetime,
    files: Mapping[str, tuple[bytes, str]],
) -> SubmissionManifest:
    return SubmissionManifest(
        submission_id=submission_id,
        broker_code=broker_code,
        insured_name=insured_name,
        received_at=received_at,
        files=[
            ManifestFile(
                name=name,
                kind=_KINDS[ctype],
                sha256=hashlib.sha256(data).hexdigest(),
                size=len(data),
                content_type=ctype,
            )
            for name, (data, ctype) in sorted(files.items())
        ],
    )
