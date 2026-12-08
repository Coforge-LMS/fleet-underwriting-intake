"""ACORD document handling shared by the seeder (Phase 2) and intake (Phase 3).

- ``acroform``: inventory, fill and read AcroForm fields (PyMuPDF).
- ``fieldmap``: per-edition maps between ACORD field names and ``SubmissionExtract`` paths.
- ``package``: which ACORD documents a submission needs and what goes on each page.
- ``variants``: flattened and scanned renderings of a filled form.
- ``schedule``: the broker's driver-schedule spreadsheet (xlsx).

PyMuPDF is AGPL-3.0 (ADR-007): it is used here for filling, flattening and rasterising.
"""
