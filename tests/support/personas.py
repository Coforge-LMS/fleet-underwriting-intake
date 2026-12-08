"""The seeded personas the tests name, and the date every pinned run uses."""

from datetime import date

AS_OF = date(2026, 12, 1)

RIDGELINE, SUMMIT, BAYOU, APEX, TITAN = (f"SUB-2026-000{n}" for n in range(1, 6))
DUPLICATE, PRAIRIE, COASTAL, GRANITE = (f"SUB-2026-000{n}" for n in range(6, 10))

# What the seed tests build: a fillable inbox and a scanned inbox, both golden.
SEED_SUBSET = [RIDGELINE, COASTAL]
