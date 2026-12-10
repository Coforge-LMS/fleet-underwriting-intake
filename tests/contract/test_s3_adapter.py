"""``S3ObjectStore`` against the ObjectStore contract, over an in-memory stand-in for boto3.

The fake answers the five S3 calls the adapter makes the way S3 does (errors included), so
the suite checks the adapter's own logic: metadata, prefixes, integrity, missing objects.
Talking to real S3 is checked by the AWS run itself.
"""

import pytest
from botocore.exceptions import ClientError

from fleetuw.adapters.storage.s3_boto import S3ObjectStore
from fleetuw.ports import ObjectStore
from tests.contract.suites import ObjectStoreContract
from tests.support.aws import FakeS3Client, client_error

PREFIX = "nk-fleetuw-"
LOGICAL = ("artifacts", "submissions-inbox")


@pytest.fixture
def client() -> FakeS3Client:
    return FakeS3Client({PREFIX + b for b in LOGICAL})


class TestS3ObjectStore(ObjectStoreContract):
    @pytest.fixture
    def store(self, client: FakeS3Client) -> ObjectStore:
        return S3ObjectStore(client=client, bucket_prefix=PREFIX)


async def test_objects_land_in_the_prefixed_bucket_and_refs_keep_the_logical_name(
    client: FakeS3Client,
) -> None:
    store = S3ObjectStore(client=client, bucket_prefix=PREFIX)
    ref = await store.put_bytes("artifacts", "extraction/S/r.json", b"{}")
    assert ("nk-fleetuw-artifacts", "extraction/S/r.json") in client.objects
    assert ref.bucket == "artifacts"


async def test_an_object_uploaded_without_the_sha_metadata_is_hashed_once(
    client: FakeS3Client,
) -> None:
    # e.g. a package copied in with `aws s3 cp`
    client.objects[("nk-fleetuw-submissions-inbox", "S/manifest.json")] = {
        "Body": b"{}",
        "ContentType": "application/json",
        "Metadata": {},
    }
    store = S3ObjectStore(client=client, bucket_prefix=PREFIX)
    ref = await store.stat("submissions-inbox", "S/manifest.json")
    assert ref is not None
    assert ref.sha256 == "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
    assert await store.get_bytes(ref) == b"{}"


async def test_a_missing_bucket_reads_as_not_found(client: FakeS3Client) -> None:
    store = S3ObjectStore(client=client, bucket_prefix="wrong-")
    assert await store.stat("artifacts", "k") is None


async def test_access_denied_is_not_swallowed(client: FakeS3Client) -> None:
    # A task role without s3:GetObject must fail loudly, not look like a missing object.
    def denied(**_: object) -> None:
        raise client_error("AccessDenied", "HeadObject")

    client.head_object = denied  # type: ignore[method-assign,assignment]
    store = S3ObjectStore(client=client, bucket_prefix=PREFIX)
    with pytest.raises(ClientError):
        await store.stat("artifacts", "k")
