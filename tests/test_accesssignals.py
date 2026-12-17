import asyncio
import io
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import UUID

import pytest

from tests.monolith import (
    SignalType,
    a_workspace_id,
    signal_body_of,
    signal_sample_of,
    signal_schema_of,
)
from tests.signals import FakeRandom, FakeSignalQueue, FakeWait
from tests.test_accesscache import OWNERS_ACCESS, TEN_O_CLOCK, Stand, token_of
from transcript.accesssignals.consumer import AccessSignals
from transcript.accesssignals.signals import (
    LoggedOut,
    MemberPermissionsChanged,
    MembershipEnded,
    UnparsedSignalError,
    parse_signal,
)
from transcript.domain.access import AccessToken, TokenId
from transcript.domain.recording import UserId

pytestmark = pytest.mark.anyio

MEMBER_SIGNALS = [SignalType.MEMBERSHIP_ENDED, SignalType.MEMBER_PERMISSIONS_CHANGED]


def sample_workspace_id() -> UUID:
    workspace_id = signal_sample_of(SignalType.MEMBERSHIP_ENDED)["workspace_id"]
    assert isinstance(workspace_id, str)
    return UUID(workspace_id)


def sample_user_id() -> UserId:
    user_id = signal_sample_of(SignalType.MEMBERSHIP_ENDED)["user_id"]
    assert isinstance(user_id, int)
    return UserId(user_id)


def sample_jti() -> TokenId:
    jti = signal_sample_of(SignalType.LOGGED_OUT)["jti"]
    assert isinstance(jti, str)
    return TokenId(jti)


def logged_out_token(user_id: UserId) -> AccessToken:
    """A token of the user with the id the monolith's sample of a logout names."""
    token = token_of(user_id, expires_at=TEN_O_CLOCK + timedelta(hours=1))
    return AccessToken(
        raw=token.raw, jti=sample_jti(), user_id=user_id, expires_at=token.expires_at
    )


class Consumer:
    """The consumer on a fake broker, in front of the real cache of `Stand`."""

    def __init__(self) -> None:
        self.stand = Stand()
        self.queue = FakeSignalQueue(observe=self.stand.cache.count_kept)
        self.random = FakeRandom()
        self.wait = FakeWait()
        self.signals = AccessSignals(
            self.queue,
            access=self.stand.cache,
            random=self.random,
            wait=self.wait,
            registry=self.stand.registry,
        )

    def counted(self, metric: str, labels: dict[str, str] | None = None) -> float:
        name = f"transcript_access_signals_{metric}_total"
        return self.stand.registry.get_sample_value(name, labels or {}) or 0.0


@pytest.fixture
async def consumer() -> AsyncIterator[Consumer]:
    """A consumer that is reading its first connection."""
    running = Consumer()
    async with running.signals.running():
        await running.queue.until_reading()
        yield running


async def kept_for(consumer: Consumer, workspace_id: UUID, token: AccessToken) -> None:
    consumer.stand.monolith.member_has(workspace_id, token.user_id, OWNERS_ACCESS)
    await consumer.stand.cache.of_member(workspace_id, token)


def times_asked(consumer: Consumer, workspace_id: UUID, token: AccessToken) -> int:
    return consumer.stand.monolith.times_asked_for(workspace_id, token)


@pytest.mark.parametrize("signal", MEMBER_SIGNALS)
def test_a_members_signal_is_parsed_from_the_monoliths_sample(signal: SignalType) -> None:
    parsed = parse_signal(str(signal), signal_body_of(signal))

    kind = MembershipEnded if signal == SignalType.MEMBERSHIP_ENDED else MemberPermissionsChanged
    assert parsed == kind(workspace_id=sample_workspace_id(), user_id=sample_user_id())


def test_a_logout_is_parsed_from_the_monoliths_sample() -> None:
    parsed = parse_signal(str(SignalType.LOGGED_OUT), signal_body_of(SignalType.LOGGED_OUT))

    assert parsed == LoggedOut(jti=sample_jti())


@pytest.mark.parametrize("signal", list(SignalType))
def test_every_field_the_schema_requires_is_one_the_parser_requires(signal: SignalType) -> None:
    required = signal_schema_of(signal)["required"]
    assert isinstance(required, list)
    assert required

    for name in required:
        assert isinstance(name, str)
        body = {key: value for key, value in signal_sample_of(signal).items() if key != name}
        with pytest.raises(UnparsedSignalError):
            parse_signal(str(signal), json.dumps(body).encode())


@pytest.mark.parametrize("signal", list(SignalType))
def test_a_field_the_monolith_adds_is_ignored(signal: SignalType) -> None:
    body = {**signal_sample_of(signal), "reason": "removed by an owner"}

    assert parse_signal(str(signal), json.dumps(body).encode()) == parse_signal(
        str(signal), signal_body_of(signal)
    )


@pytest.mark.parametrize("signal", MEMBER_SIGNALS)
def test_the_schemas_bounds_on_a_member_are_the_parsers(signal: SignalType) -> None:
    properties = signal_schema_of(signal)["properties"]
    assert isinstance(properties, dict)
    user_id = properties["user_id"]
    workspace_id = properties["workspace_id"]
    assert isinstance(user_id, dict)
    assert isinstance(workspace_id, dict)
    assert user_id["minimum"] == 1
    assert workspace_id["pattern"] == (
        "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    )


def test_the_schemas_bound_on_a_token_id_is_the_parsers() -> None:
    properties = signal_schema_of(SignalType.LOGGED_OUT)["properties"]
    assert isinstance(properties, dict)
    jti = properties["jti"]
    assert isinstance(jti, dict)
    assert (jti["type"], jti["minLength"]) == ("string", 1)


@pytest.mark.parametrize(
    ("type_name", "body"),
    [
        pytest.param(
            "workspace.renamed", signal_body_of(SignalType.MEMBERSHIP_ENDED), id="an unknown type"
        ),
        pytest.param(None, signal_body_of(SignalType.MEMBERSHIP_ENDED), id="no type"),
        pytest.param(
            "App\\Workspace\\Contract\\Signal\\MembershipEnded",
            signal_body_of(SignalType.MEMBERSHIP_ENDED),
            id="a php class for a type",
        ),
        pytest.param(str(SignalType.MEMBERSHIP_ENDED), b"{", id="not json"),
        pytest.param(str(SignalType.MEMBERSHIP_ENDED), b"\xff\xfe", id="not utf-8"),
        pytest.param(str(SignalType.MEMBERSHIP_ENDED), b"[]", id="not an object"),
        pytest.param(
            str(SignalType.MEMBERSHIP_ENDED), b"[" * 100_000 + b"]" * 100_000, id="nested deeply"
        ),
        pytest.param(
            str(SignalType.MEMBERSHIP_ENDED),
            signal_body_of(SignalType.MEMBERSHIP_ENDED, {"user_id": 0}),
            id="user id 0",
        ),
        pytest.param(
            str(SignalType.MEMBERSHIP_ENDED),
            json.dumps({**signal_sample_of(SignalType.MEMBERSHIP_ENDED), "user_id": True}).encode(),
            id="a user id that is a boolean",
        ),
        pytest.param(
            str(SignalType.MEMBERSHIP_ENDED),
            json.dumps({**signal_sample_of(SignalType.MEMBERSHIP_ENDED), "user_id": "42"}).encode(),
            id="a user id that is a text",
        ),
        pytest.param(
            str(SignalType.MEMBERSHIP_ENDED),
            signal_body_of(SignalType.MEMBERSHIP_ENDED, {"user_id": 2**63}),
            id="a user id past 64 bits",
        ),
        pytest.param(
            str(SignalType.MEMBER_PERMISSIONS_CHANGED),
            signal_body_of(SignalType.MEMBER_PERMISSIONS_CHANGED, {"workspace_id": "a workspace"}),
            id="a workspace id that is no uuid",
        ),
        pytest.param(
            str(SignalType.MEMBER_PERMISSIONS_CHANGED),
            signal_body_of(
                SignalType.MEMBER_PERMISSIONS_CHANGED,
                {"workspace_id": "0193F2D4-5B7A-7C3E-9A1B-2C4D6E8F0A1B"},
            ),
            id="a workspace id in capitals, which the schema refuses",
        ),
        pytest.param(
            str(SignalType.MEMBER_PERMISSIONS_CHANGED),
            signal_body_of(
                SignalType.MEMBER_PERMISSIONS_CHANGED,
                {"workspace_id": "{0193f2d4-5b7a-7c3e-9a1b-2c4d6e8f0a1b}"},
            ),
            id="a workspace id in braces",
        ),
        pytest.param(
            str(SignalType.LOGGED_OUT),
            signal_body_of(SignalType.LOGGED_OUT, {"jti": ""}),
            id="an empty token id",
        ),
        pytest.param(
            str(SignalType.LOGGED_OUT),
            json.dumps({"jti": 42}).encode(),
            id="a token id that is a number",
        ),
    ],
)
def test_a_message_that_is_not_the_monoliths_signal_is_not_parsed(
    type_name: str | None, body: bytes
) -> None:
    with pytest.raises(UnparsedSignalError):
        parse_signal(type_name, body)


@pytest.mark.parametrize("signal", MEMBER_SIGNALS)
async def test_a_members_signal_forgets_them_in_that_workspace_only(
    consumer: Consumer, signal: SignalType
) -> None:
    member = sample_user_id()
    workspace_id = sample_workspace_id()
    other_workspace_id = a_workspace_id()
    token = token_of(member)
    other_member = token_of(UserId(member + 1))
    await kept_for(consumer, workspace_id, token)
    await kept_for(consumer, other_workspace_id, token)
    await kept_for(consumer, workspace_id, other_member)

    await consumer.queue.deliver(str(signal), signal_body_of(signal))
    await consumer.stand.cache.of_member(workspace_id, token)
    await consumer.stand.cache.of_member(other_workspace_id, token)
    await consumer.stand.cache.of_member(workspace_id, other_member)

    assert times_asked(consumer, workspace_id, token) == 2
    assert times_asked(consumer, other_workspace_id, token) == 1
    assert times_asked(consumer, workspace_id, other_member) == 1
    assert consumer.counted("handled", {"type": str(signal)}) == 1


async def test_a_logout_forgets_that_token_and_not_another_of_the_member(
    consumer: Consumer,
) -> None:
    workspace_id = a_workspace_id()
    logged_out = logged_out_token(UserId(7))
    second_device = token_of(UserId(7))
    await kept_for(consumer, workspace_id, logged_out)
    await kept_for(consumer, workspace_id, second_device)

    await consumer.queue.deliver(str(SignalType.LOGGED_OUT), signal_body_of(SignalType.LOGGED_OUT))
    await consumer.stand.cache.of_member(workspace_id, logged_out)
    await consumer.stand.cache.of_member(workspace_id, second_device)

    assert times_asked(consumer, workspace_id, logged_out) == 2
    assert times_asked(consumer, workspace_id, second_device) == 1


async def test_the_same_signal_twice_forgets_as_once(consumer: Consumer) -> None:
    workspace_id = sample_workspace_id()
    token = token_of(sample_user_id())
    await kept_for(consumer, workspace_id, token)

    for _ in range(2):
        await consumer.queue.deliver(
            str(SignalType.MEMBERSHIP_ENDED), signal_body_of(SignalType.MEMBERSHIP_ENDED)
        )
    await consumer.stand.cache.of_member(workspace_id, token)
    await consumer.stand.cache.of_member(workspace_id, token)

    assert times_asked(consumer, workspace_id, token) == 2
    assert consumer.counted("handled", {"type": str(SignalType.MEMBERSHIP_ENDED)}) == 2


async def test_a_message_that_is_not_a_signal_is_logged_acknowledged_and_counted(
    consumer: Consumer, logs: io.StringIO
) -> None:
    workspace_id = sample_workspace_id()
    token = token_of(sample_user_id())
    await kept_for(consumer, workspace_id, token)

    await consumer.queue.deliver("workspace.renamed", signal_body_of(SignalType.MEMBERSHIP_ENDED))
    await consumer.queue.deliver(str(SignalType.MEMBERSHIP_ENDED), b"{")
    await consumer.stand.cache.of_member(workspace_id, token)

    assert times_asked(consumer, workspace_id, token) == 1
    assert consumer.counted("unparsed") == 2
    lines = [json.loads(line) for line in logs.getvalue().splitlines()]
    unparsed = [line for line in lines if line.get("message", "").startswith("a message")]
    assert [line.get("type") for line in unparsed] == [
        "workspace.renamed",
        "workspace.membership_ended",
    ]


async def test_a_new_connection_empties_the_cache_before_the_first_delivery() -> None:
    running = Consumer()
    await kept_for(running, a_workspace_id(), token_of(UserId(7)))

    async with running.signals.running():
        await running.queue.until_reading()

        assert running.queue.observed_at_first_read == [0]
        assert running.stand.counted("emptyings") == 1
        assert running.counted("connections") == 1


async def test_while_connected_an_answer_is_kept_15_minutes(consumer: Consumer) -> None:
    workspace_id = a_workspace_id()
    token = token_of(UserId(7), expires_at=TEN_O_CLOCK + timedelta(hours=1))
    await kept_for(consumer, workspace_id, token)

    consumer.stand.clock.passes(15 * 60 - 1)
    await consumer.stand.cache.of_member(workspace_id, token)

    assert times_asked(consumer, workspace_id, token) == 1


async def test_a_lost_connection_cuts_what_is_kept_to_5_minutes(consumer: Consumer) -> None:
    workspace_id = a_workspace_id()
    token = token_of(UserId(7), expires_at=TEN_O_CLOCK + timedelta(hours=1))
    await kept_for(consumer, workspace_id, token)

    await consumer.queue.lose()
    await consumer.wait.until_waiting(times=1)
    consumer.stand.clock.passes(5 * 60)
    await consumer.stand.cache.of_member(workspace_id, token)

    assert times_asked(consumer, workspace_id, token) == 2


async def test_a_reconnect_waits_a_random_delay_then_empties_the_cache_again(
    consumer: Consumer,
) -> None:
    workspace_id = a_workspace_id()
    token = token_of(UserId(7))

    await consumer.queue.lose()
    await consumer.wait.until_waiting(times=1)
    await kept_for(consumer, workspace_id, token)
    assert consumer.queue.attempts == 1
    consumer.wait.release()
    await consumer.queue.until_reading(connection=2)

    assert consumer.random.ranges == [(0.0, 5.0)]
    assert consumer.wait.waited == [2.5]
    assert consumer.queue.observed_at_first_read == [0, 0]
    assert consumer.stand.counted("emptyings") == 2
    assert consumer.counted("connections") == 2


async def test_each_refused_reconnect_doubles_the_range_of_the_delay_up_to_a_minute(
    consumer: Consumer,
) -> None:
    consumer.queue.refuses_next(5)

    await consumer.queue.lose()
    for attempt in range(1, 7):
        await consumer.wait.until_waiting(times=attempt)
        consumer.wait.release()
    await consumer.queue.until_reading(connection=2)

    assert consumer.random.ranges == [
        (0.0, 5.0),
        (0.0, 10.0),
        (0.0, 20.0),
        (0.0, 40.0),
        (0.0, 60.0),
        (0.0, 60.0),
    ]
    assert consumer.queue.attempts == 7


async def test_a_connection_made_starts_the_delays_from_their_first_range_again(
    consumer: Consumer,
) -> None:
    consumer.queue.refuses_next(2)
    await consumer.queue.lose()
    for attempt in range(1, 4):
        await consumer.wait.until_waiting(times=attempt)
        consumer.wait.release()
    await consumer.queue.until_reading(connection=2)

    await consumer.queue.lose()
    await consumer.wait.until_waiting(times=4)

    assert consumer.random.ranges[-1] == (0.0, 5.0)


async def test_the_first_connection_is_made_at_once_and_a_refused_one_waits() -> None:
    running = Consumer()
    running.queue.refuses_next(1)

    async with running.signals.running():
        await running.queue.until_attempted(times=1)
        await running.wait.until_waiting(times=1)

        assert running.random.ranges == [(0.0, 5.0)]
        assert running.queue.connections == 0


async def test_stopping_closes_the_connection_and_waits_for_the_consumer() -> None:
    running = Consumer()

    async with running.signals.running():
        await running.queue.until_reading()

    assert not running.queue.open


async def test_stopping_during_a_delay_ends_the_wait() -> None:
    running = Consumer()
    running.queue.refuses_next(1)

    async with running.signals.running():
        await running.wait.until_waiting(times=1)

    assert running.wait.cancelled == 1
    assert running.queue.attempts == 1


async def test_a_consumer_stopped_leaves_the_cache_keeping_5_minutes() -> None:
    running = Consumer()
    workspace_id = a_workspace_id()
    token = token_of(UserId(7), expires_at=TEN_O_CLOCK + timedelta(hours=1))

    async with running.signals.running():
        await running.queue.until_reading()
        await kept_for(running, workspace_id, token)
    running.stand.clock.passes(5 * 60)
    await running.stand.cache.of_member(workspace_id, token)

    assert times_asked(running, workspace_id, token) == 2


async def test_a_signal_while_the_monolith_is_asked_leaves_the_answer_unkept(
    consumer: Consumer,
) -> None:
    workspace_id = sample_workspace_id()
    token = token_of(sample_user_id())
    consumer.stand.monolith.member_has(workspace_id, token.user_id, OWNERS_ACCESS)
    released = consumer.stand.monolith.holds_calls()
    reading = asyncio.create_task(consumer.stand.cache.of_member(workspace_id, token))
    await consumer.stand.monolith.until_asked(times=1)

    await consumer.queue.deliver(
        str(SignalType.MEMBERSHIP_ENDED), signal_body_of(SignalType.MEMBERSHIP_ENDED)
    )
    released.set()

    assert await reading == OWNERS_ACCESS
    assert consumer.stand.cache.count_kept() == 0
