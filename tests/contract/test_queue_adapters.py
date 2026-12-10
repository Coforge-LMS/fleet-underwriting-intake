"""Queue adapters against the MessageQueue contract: in memory, and SQS over a stand-in client."""

from collections.abc import Callable

import pytest

from fleetuw.adapters.memory.queue import InMemoryQueue
from fleetuw.adapters.queue.sqs import SqsQueue
from fleetuw.ports.queue import MessageQueue
from tests.contract.queue_suite import MessageQueueContract
from tests.support.aws import FakeSqsClient, ManualClock

QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/111122223333/fleetuw-intake"


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


class TestInMemoryQueue(MessageQueueContract):
    @pytest.fixture
    def memory(self, clock: ManualClock) -> InMemoryQueue:
        return InMemoryQueue(visibility_s=900, clock=clock)

    @pytest.fixture
    def queue(self, memory: InMemoryQueue) -> MessageQueue:
        return memory

    @pytest.fixture
    def send(self, memory: InMemoryQueue) -> Callable[[str], object]:
        return memory.send

    @pytest.fixture
    def advance(self, clock: ManualClock) -> Callable[[float], None]:
        return clock.advance


class TestSqsQueue(MessageQueueContract):
    @pytest.fixture
    def client(self, clock: ManualClock) -> FakeSqsClient:
        return FakeSqsClient(QUEUE_URL, clock, visibility_s=900)

    @pytest.fixture
    def queue(self, client: FakeSqsClient) -> MessageQueue:
        return SqsQueue(client=client, queue_url=QUEUE_URL)

    @pytest.fixture
    def send(self, client: FakeSqsClient) -> Callable[[str], object]:
        return client.send

    @pytest.fixture
    def advance(self, clock: ManualClock) -> Callable[[float], None]:
        return clock.advance


async def test_sqs_long_polls_and_asks_for_the_receive_count(clock: ManualClock) -> None:
    client = FakeSqsClient(QUEUE_URL, clock)
    await SqsQueue(client=client, queue_url=QUEUE_URL).receive(max_messages=1, wait_s=20)
    [call] = client.receive_calls
    assert call["WaitTimeSeconds"] == 20  # long polling: one request waits for a message
    assert call["MaxNumberOfMessages"] == 1
    assert "ApproximateReceiveCount" in call["MessageSystemAttributeNames"]


def test_sqs_reads_the_queue_url_and_region_from_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.support.factories import make_settings

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")  # boto3 builds a client without calling
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    q = SqsQueue(settings=make_settings(aws_region="us-west-2", intake_queue_url=QUEUE_URL))
    assert q.queue_url == QUEUE_URL
    assert q.client.meta.region_name == "us-west-2"
