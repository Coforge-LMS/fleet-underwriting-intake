"""Presigned URLs are signed for the host a browser can reach (no network call to sign)."""

from urllib.parse import parse_qs, urlsplit

from fleetuw.adapters.storage.s3_minio import MinioObjectStore
from fleetuw.contracts.refs import ObjectRef
from tests.support.factories import make_settings

REF = ObjectRef(bucket="artifacts", key="quote/SUB-1/r1.pdf", sha256="a" * 64)


async def test_urls_are_signed_for_the_public_url_with_the_expiry() -> None:
    settings = make_settings(minio_public_url="http://localhost:9000")
    url = urlsplit(await MinioObjectStore(settings=settings).presigned_get_url(REF, expires_s=60))
    assert (url.scheme, url.netloc, url.path) == ("http", "localhost:9000", f"/artifacts/{REF.key}")
    query = parse_qs(url.query)
    assert query["X-Amz-Expires"] == ["60"]
    assert "X-Amz-Signature" in query


async def test_https_public_urls_stay_https() -> None:
    settings = make_settings(minio_public_url="https://files.example.test")
    url = await MinioObjectStore(settings=settings).presigned_get_url(REF)
    assert url.startswith("https://files.example.test/artifacts/")
