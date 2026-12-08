"""Where the repository's files are, for every test. Never build a path from the cwd."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"
CONTRACTS = ROOT / "contracts"
