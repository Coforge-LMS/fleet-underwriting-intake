"""The Python constants are the source of truth; the init scripts must agree with them."""

from fleetuw.config import infra
from tests.support.paths import ROOT


def test_minio_init_script_creates_exactly_the_buckets() -> None:
    script = (ROOT / "infra/minio/init.sh").read_text()
    line = next(ln for ln in script.splitlines() if ln.startswith("for bucket in "))
    assert line.removeprefix("for bucket in ").removesuffix("; do").split() == list(infra.BUCKETS)
    assert infra.INBOX_TRIGGER_SUFFIX in script
