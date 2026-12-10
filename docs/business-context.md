# Business context

## Why intake
Commercial auto has been a hard, unprofitable line for carriers for years, and underwriters
spend most of their time *gathering* data instead of judging risk. Every broker submission
starts with someone re-keying ACORD applications and vehicle and driver schedules by hand: slow,
inconsistent between people, and with no record of where each value came from.

Intake removes that step. It turns a raw broker package into a structured, validated
`SubmissionExtract` in which every field records the document, path and confidence it came from,
and it flags what a human must look at.

## The scenario
**Acme Commercial Insurance** (a fictional carrier) writes commercial auto for **small and
mid-size trucking fleets (5–50 power units)**, through wholesale brokers.

> A broker sends a submission for **Ridgeline Freight LLC** (`SUB-2026-0001`): 12 tractors,
> 14 drivers, garaged in Ohio. The package holds the broker's email, filled **ACORD 125, 127,
> 129 and 163** PDFs, a driver schedule (xlsx) and three years of loss runs.

The seed generator (`config/seed/scenarios.yaml`) produces packages like this one for several
fleets, as **fillable**, **flattened** or **scanned** PDFs, with known defects planted in some.

## What intake does
1. Identifies each PDF's ACORD form and edition. PDFs that are not ACORD forms, such as loss
   runs, are listed in the report and skipped.
2. Reads each form the cheapest way that works: AcroForm fields, or images of the pages plus
   the LLM ([ADR-005](adr/ADR-005-model-tiers.md)). A VIN the LLM read that the page does not
   confirm is sent to a person.
3. Fills in from the driver schedule what the 127 and 163 do not carry.
4. Validates the result and raises data-quality flags: vehicle or driver count mismatch, an
   invalid VIN, a missing required field, an unknown form edition, or a document it could not
   read.
5. Writes the extract and a report (per-document identification, errors, conflicts and cost) to
   MinIO.

Clearance, vendor enrichment, rating and the underwriting decision are not part of this
codebase.

All companies, people, licence numbers and prices are synthetic.
