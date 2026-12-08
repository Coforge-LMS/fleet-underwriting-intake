"""Port contract suites. Each adapter of a port subclasses the suite and provides a fixture."""

import hashlib

import pytest

from fleetuw.contracts.refs import ObjectRef
from fleetuw.ports import LLMProvider, ObjectStore
from fleetuw.ports.llm import LlmRequest
from fleetuw.ports.storage import ObjectIntegrityError, ObjectNotFoundError, get_model, put_model
from tests.support.factories import SHA
from tests.support.llm import Answer


class ObjectStoreContract:
    @pytest.fixture
    def store(self) -> ObjectStore:
        raise NotImplementedError

    def test_satisfies_the_port(self, store: ObjectStore) -> None:
        assert isinstance(store, ObjectStore)

    async def test_put_returns_a_content_pinned_ref(self, store: ObjectStore) -> None:
        ref = await store.put_bytes("artifacts", "a/b.json", b"{}", content_type="application/json")
        assert ref.bucket == "artifacts"
        assert ref.key == "a/b.json"
        assert ref.sha256 == hashlib.sha256(b"{}").hexdigest()
        assert ref.size == 2
        assert await store.get_bytes(ref) == b"{}"

    async def test_put_is_idempotent_for_identical_bytes(self, store: ObjectStore) -> None:
        a = await store.put_bytes("artifacts", "k", b"x")
        b = await store.put_bytes("artifacts", "k", b"x")
        assert a == b

    async def test_overwritten_object_fails_integrity_check(self, store: ObjectStore) -> None:
        old = await store.put_bytes("artifacts", "k", b"v1")
        await store.put_bytes("artifacts", "k", b"v2")
        with pytest.raises(ObjectIntegrityError):
            await store.get_bytes(old)

    async def test_missing_object(self, store: ObjectStore) -> None:
        missing = ObjectRef(bucket="artifacts", key="nope", sha256=SHA)
        with pytest.raises(ObjectNotFoundError):
            await store.get_bytes(missing)
        assert await store.stat("artifacts", "nope") is None

    async def test_stat_returns_the_current_ref(self, store: ObjectStore) -> None:
        ref = await store.put_bytes("artifacts", "s", b"abc")
        assert await store.stat("artifacts", "s") == ref

    async def test_model_helpers_round_trip(self, store: ObjectStore) -> None:
        ref = ObjectRef(bucket="artifacts", key="x", sha256=SHA)
        stored = await put_model(store, "artifacts", "model.json", ref)
        assert await get_model(store, stored, ObjectRef) == ref

    async def test_presigned_url_names_the_object(self, store: ObjectStore) -> None:
        ref = await store.put_bytes("artifacts", "p/q.pdf", b"%PDF")
        url = await store.presigned_get_url(ref, expires_s=60)
        assert "p/q.pdf" in url

    async def test_put_if_changed_skips_identical_bytes(self, store: ObjectStore) -> None:
        first, written = await store.put_if_changed("artifacts", "c", b"v1", content_type="a/b")
        assert written
        assert await store.put_if_changed("artifacts", "c", b"v1", content_type="a/b") == (
            first,
            False,
        )
        second, written = await store.put_if_changed("artifacts", "c", b"v2", content_type="a/b")
        assert written
        assert await store.get_bytes(second) == b"v2"

    async def test_read_returns_the_current_bytes(self, store: ObjectStore) -> None:
        await store.put_bytes("artifacts", "r", b"v1")
        await store.put_bytes("artifacts", "r", b"v2")
        assert await store.read("artifacts", "r") == b"v2"
        with pytest.raises(ObjectNotFoundError):
            await store.read("artifacts", "nope")

    async def test_list_keys_by_prefix_then_delete(self, store: ObjectStore) -> None:
        for key in ("list/b", "list/a", "other"):
            await store.put_bytes("artifacts", key, b"x")
        assert await store.list_keys("artifacts", "list/") == ["list/a", "list/b"]
        await store.delete("artifacts", "list/a")
        await store.delete("artifacts", "list/a")  # already gone: not an error
        assert await store.list_keys("artifacts", "list/") == ["list/b"]


LLM_ANSWER = Answer(city="Columbus", population=905748)
LLM_TEXT = "Ridgeline Freight is a clean intermediate-radius risk."


def _llm_request(item: str) -> LlmRequest:
    return LlmRequest(
        model="claude-sonnet-5-5",
        system="You extract facts.",
        messages=[{"role": "user", "content": f"question {item}"}],
        max_tokens=256,
        effort="low",
        idempotency_key=f"SUB-2026-0001:contract:{item}",
    )


LLM_PARSE, LLM_TEXT_REQ, LLM_REFUSE = (_llm_request(i) for i in ("parse", "text", "refuse"))


class LLMProviderContract:
    @pytest.fixture
    def llm(self) -> LLMProvider:
        raise NotImplementedError

    def test_satisfies_the_port(self, llm: LLMProvider) -> None:
        assert isinstance(llm, LLMProvider)

    async def test_parse_returns_a_validated_model_and_usage(self, llm: LLMProvider) -> None:
        result = await llm.parse(LLM_PARSE, Answer)
        assert result.value == LLM_ANSWER
        assert isinstance(result.value, Answer)
        assert result.usage.input_tokens > 0
        assert result.model == "claude-sonnet-5-5"

    async def test_complete_returns_text(self, llm: LLMProvider) -> None:
        result = await llm.complete(LLM_TEXT_REQ)
        assert result.text == LLM_TEXT
        assert result.stop_reason == "end_turn"

    async def test_refusal_is_none_not_an_error(self, llm: LLMProvider) -> None:
        result = await llm.parse(LLM_REFUSE, Answer)
        assert result.value is None
        assert result.stop_reason == "refusal"
        assert result.usage.input_tokens > 0  # still metered
