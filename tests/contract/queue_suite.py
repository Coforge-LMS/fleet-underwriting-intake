"""The MessageQueue port contract. Each queue adapter subclasses it and provides the fixtures."""

from collections.abc import Callable

import pytest

from fleetuw.ports.queue import MessageQueue


class MessageQueueContract:
    """A queue whose received messages stay hidden for 900 s unless deleted or extended.

    Fixtures: ``send`` puts a message on the queue the way S3 does; ``advance`` moves the
    queue's clock forward, so timeouts pass without sleeping.
    """

    @pytest.fixture
    def queue(self) -> MessageQueue:
        raise NotImplementedError

    @pytest.fixture
    def send(self) -> Callable[[str], object]:
        raise NotImplementedError

    @pytest.fixture
    def advance(self) -> Callable[[float], None]:
        raise NotImplementedError

    def test_satisfies_the_port(self, queue: MessageQueue) -> None:
        assert isinstance(queue, MessageQueue)

    async def test_an_empty_queue_returns_no_messages(self, queue: MessageQueue) -> None:
        assert await queue.receive(wait_s=0) == []

    async def test_a_message_is_received_with_its_body_and_first_delivery(
        self, queue: MessageQueue, send: Callable[[str], object]
    ) -> None:
        send('{"Records": []}')
        [msg] = await queue.receive(wait_s=0)
        assert msg.body == '{"Records": []}'
        assert msg.receive_count == 1
        assert msg.id
        assert msg.receipt

    async def test_a_received_message_is_hidden_from_the_next_receive(
        self, queue: MessageQueue, send: Callable[[str], object]
    ) -> None:
        send("a")
        assert len(await queue.receive(wait_s=0)) == 1
        assert await queue.receive(wait_s=0) == []

    async def test_a_message_not_deleted_comes_back_after_the_timeout(
        self,
        queue: MessageQueue,
        send: Callable[[str], object],
        advance: Callable[[float], None],
    ) -> None:
        send("a")
        await queue.receive(wait_s=0)
        advance(901)
        [again] = await queue.receive(wait_s=0)
        assert (again.body, again.receive_count) == ("a", 2)

    async def test_a_deleted_message_never_comes_back(
        self,
        queue: MessageQueue,
        send: Callable[[str], object],
        advance: Callable[[float], None],
    ) -> None:
        send("a")
        [msg] = await queue.receive(wait_s=0)
        await queue.delete(msg)
        advance(901)
        assert await queue.receive(wait_s=0) == []

    async def test_extend_keeps_a_message_hidden_past_the_timeout(
        self,
        queue: MessageQueue,
        send: Callable[[str], object],
        advance: Callable[[float], None],
    ) -> None:
        send("a")
        [msg] = await queue.receive(wait_s=0)
        advance(600)
        await queue.extend(msg, 900)  # hidden until 1500
        advance(600)  # 1200: past the first timeout
        assert await queue.receive(wait_s=0) == []
        advance(301)
        assert len(await queue.receive(wait_s=0)) == 1

    async def test_receive_returns_at_most_max_messages(
        self, queue: MessageQueue, send: Callable[[str], object]
    ) -> None:
        for body in "abc":
            send(body)
        assert len(await queue.receive(max_messages=2, wait_s=0)) == 2
        assert len(await queue.receive(max_messages=2, wait_s=0)) == 1
