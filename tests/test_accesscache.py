import asyncio
import secrets
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from prometheus_client import CollectorRegistry

from tests.monolith import a_workspace_id
from transcript.accesscache.cache import AccessCache
from transcript.domain.access import (
    AccessToken,
    AccessTokenRefusedError,
    AccessUnknownError,
    MemberAccess,
    TokenId,
)
from transcript.domain.recording import UserId

pytestmark = pytest.mark.anyio

OWNER = UserId(7)
VIEWER = UserId(8)
OWNERS_ACCESS = MemberAccess(permissions=frozenset({"view", "host_meetings"}))
NOT_A_MEMBER = MemberAccess(permissions=frozenset())
# A test that waits for what never happens fails instead of hanging the run.
WAITS_AT_MOST_SECONDS = 2.0
TEN_O_CLOCK = datetime(2126, 11, 14, 10, 0, tzinfo=UTC)


def token_of(
    user_id: UserId, *, expires_at: datetime = TEN_O_CLOCK + timedelta(minutes=15)
) -> AccessToken:
    """A token of the user as the monolith issues one at ten o'clock: good for fifteen
    minutes, longer than any answer is kept, unless it is said to expire sooner. No two are
    alike, as two devices of the user hold two."""
    jti = TokenId(secrets.token_hex(16))
    return AccessToken(
        raw=f"the access token {jti} of user {user_id}",
        jti=jti,
        user_id=user_id,
        expires_at=expires_at,
    )


OWNERS_TOKEN = token_of(OWNER)
VIEWERS_TOKEN = token_of(VIEWER)


class Clock:
    """The wall clock and the monotonic one, which move together until the wall clock is
    set back, as NTP may do."""

    def __init__(self) -> None:
        self._wall = TEN_O_CLOCK
        self._monotonic = 1000.0

    def wall(self) -> datetime:
        return self._wall

    def monotonic(self) -> float:
        return self._monotonic

    def passes(self, seconds: float) -> None:
        self._wall += timedelta(seconds=seconds)
        self._monotonic += seconds

    def is_set_back(self, seconds: float) -> None:
        self._wall -= timedelta(seconds=seconds)


class FakeAccess:
    """The monolith behind the `Access` protocol: it answers for the user a token names, as
    the monolith does, that they are not a member until told otherwise. It counts its calls
    by token and, while held, keeps every call waiting until released."""

    def __init__(self) -> None:
        self._members: dict[tuple[UUID, UserId], MemberAccess] = {}
        self._refused: set[str] = set()
        self._failing = False
        self._held: asyncio.Event | None = None
        self._calls: Counter[tuple[UUID, str]] = Counter()
        self._asked = asyncio.Condition()
        self.cancelled_calls = 0

    async def of_member(self, workspace_id: UUID, token: AccessToken) -> MemberAccess:
        async with self._asked:
            self._calls[workspace_id, token.raw] += 1
            self._asked.notify_all()
        if self._held is not None:
            try:
                await self._held.wait()
            except asyncio.CancelledError:
                self.cancelled_calls += 1
                raise
        if self._failing:
            raise AccessUnknownError(
                workspace_id=workspace_id,
                user_id=token.user_id,
                waited_seconds=0.0,
                cause="answered 500",
            )
        if token.raw in self._refused:
            raise AccessTokenRefusedError(workspace_id=workspace_id, user_id=token.user_id)
        return self._members.get((workspace_id, token.user_id), NOT_A_MEMBER)

    def refuses(self, token: AccessToken) -> None:
        """Answer for the token as the monolith does for one logged out."""
        self._refused.add(token.raw)

    def member_has(self, workspace_id: UUID, user_id: UserId, access: MemberAccess) -> None:
        self._members[workspace_id, user_id] = access

    def fails(self) -> None:
        self._failing = True

    def answers_again(self) -> None:
        self._failing = False

    def holds_calls(self) -> asyncio.Event:
        """Every call from now on waits until the returned event is set."""
        self._held = asyncio.Event()
        return self._held

    async def until_asked(self, *, times: int) -> None:
        async with asyncio.timeout(WAITS_AT_MOST_SECONDS), self._asked:
            await self._asked.wait_for(lambda: self._calls.total() >= times)

    def times_asked_for(self, workspace_id: UUID, token: AccessToken) -> int:
        return self._calls[workspace_id, token.raw]


class Ticks:
    """Ticks given by the test one at a time: `tick` returns once the sweep has handled the
    tick and waits for the next one."""

    def __init__(self) -> None:
        self._given: asyncio.Queue[None] = asyncio.Queue()
        self._asked_for = 0
        self.awaited = False
        self._changed = asyncio.Condition()

    def __aiter__(self) -> "Ticks":
        return self

    async def __anext__(self) -> None:
        async with self._changed:
            self._asked_for += 1
            self.awaited = True
            self._changed.notify_all()
        try:
            await self._given.get()
        finally:
            self.awaited = False

    async def until_awaited(self) -> None:
        async with asyncio.timeout(WAITS_AT_MOST_SECONDS), self._changed:
            await self._changed.wait_for(lambda: self.awaited)

    async def tick(self) -> None:
        async with asyncio.timeout(WAITS_AT_MOST_SECONDS), self._changed:
            await self._changed.wait_for(lambda: self.awaited)
            asked_for = self._asked_for
            self._given.put_nowait(None)
            await self._changed.wait_for(lambda: self._asked_for > asked_for)


class Stand:
    def __init__(self) -> None:
        self.monolith = FakeAccess()
        self.clock = Clock()
        self.registry = CollectorRegistry()
        self.cache = AccessCache(
            self.monolith,
            wall_clock=self.clock.wall,
            monotonic_clock=self.clock.monotonic,
            registry=self.registry,
        )

    def counted(self, metric: str) -> float:
        return self.registry.get_sample_value(f"transcript_access_{metric}_total") or 0.0


@pytest.fixture
def stand() -> Stand:
    return Stand()


@pytest.mark.parametrize(
    ("seconds_later", "calls"),
    [
        pytest.param(5 * 60 - 1, 1, id="within 5 minutes"),
        pytest.param(5 * 60, 2, id="after 5 minutes"),
    ],
)
async def test_a_members_access_is_kept_5_minutes_before_signals_are_followed(
    stand: Stand, seconds_later: int, calls: int
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)

    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    stand.clock.passes(seconds_later)
    access = await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    assert access == OWNERS_ACCESS
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == calls


@pytest.mark.parametrize(
    ("seconds_later", "calls"),
    [
        pytest.param(15 * 60 - 1, 1, id="within 15 minutes"),
        pytest.param(15 * 60, 2, id="after 15 minutes"),
    ],
)
async def test_a_members_access_is_kept_15_minutes_while_signals_are_followed(
    stand: Stand, seconds_later: int, calls: int
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    long_lived = token_of(OWNER, expires_at=TEN_O_CLOCK + timedelta(hours=1))
    stand.cache.empty_and_follow_signals()

    await stand.cache.of_member(workspace_id, long_lived)
    stand.clock.passes(seconds_later)
    await stand.cache.of_member(workspace_id, long_lived)

    assert stand.monolith.times_asked_for(workspace_id, long_lived) == calls


@pytest.mark.parametrize("follows_signals", [False, True], ids=["without signals", "with signals"])
@pytest.mark.parametrize(
    ("seconds_later", "calls"),
    [
        pytest.param(29, 1, id="within 30 seconds"),
        pytest.param(30, 2, id="after 30 seconds"),
    ],
)
async def test_a_member_without_view_is_kept_30_seconds_as_a_refusal(
    stand: Stand, *, follows_signals: bool, seconds_later: int, calls: int
) -> None:
    if follows_signals:
        stand.cache.empty_and_follow_signals()
    workspace_id = a_workspace_id()
    stand.monolith.member_has(
        workspace_id, VIEWER, MemberAccess(permissions=frozenset({"host_meetings"}))
    )

    await stand.cache.of_member(workspace_id, VIEWERS_TOKEN)
    stand.clock.passes(seconds_later)
    await stand.cache.of_member(workspace_id, VIEWERS_TOKEN)

    assert stand.monolith.times_asked_for(workspace_id, VIEWERS_TOKEN) == calls


@pytest.mark.parametrize(
    ("seconds_later", "calls"),
    [
        pytest.param(29, 1, id="within 30 seconds"),
        pytest.param(30, 2, id="after 30 seconds"),
    ],
)
async def test_a_refusal_is_kept_30_seconds(stand: Stand, seconds_later: int, calls: int) -> None:
    workspace_id = a_workspace_id()

    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    stand.clock.passes(seconds_later)
    access = await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    assert access == NOT_A_MEMBER
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == calls


async def test_a_refusal_of_a_workspace_id_the_monolith_cannot_have_is_not_kept(
    stand: Stand,
) -> None:
    workspace_id = uuid.uuid4()

    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    access = await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    assert access == NOT_A_MEMBER
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 2
    assert stand.cache.count_kept() == 0


@pytest.mark.parametrize(
    ("other", "access"),
    [
        pytest.param(
            lambda workspace_id: (workspace_id, VIEWERS_TOKEN), NOT_A_MEMBER, id="another member"
        ),
        pytest.param(
            lambda workspace_id: (workspace_id, token_of(OWNER)),
            OWNERS_ACCESS,
            id="a second device of the member",
        ),
        pytest.param(
            lambda _: (a_workspace_id(), OWNERS_TOKEN), NOT_A_MEMBER, id="another workspace"
        ),
    ],
)
async def test_another_token_or_workspace_is_asked_for_on_its_own(
    stand: Stand,
    other: Callable[[UUID], tuple[UUID, AccessToken]],
    access: MemberAccess,
) -> None:
    workspace_id = a_workspace_id()
    other_workspace_id, other_token = other(workspace_id)
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)

    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    answer = await stand.cache.of_member(other_workspace_id, other_token)

    assert answer == access
    assert stand.monolith.times_asked_for(other_workspace_id, other_token) == 1


@pytest.mark.parametrize(
    ("seconds_later", "calls"),
    [
        pytest.param(2 * 60 - 1, 1, id="before the token expires"),
        pytest.param(2 * 60, 2, id="once the token expires"),
    ],
)
async def test_a_members_access_is_not_kept_past_the_expiry_of_their_token(
    stand: Stand, seconds_later: int, calls: int
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    expiring = token_of(OWNER, expires_at=TEN_O_CLOCK + timedelta(minutes=2))

    await stand.cache.of_member(workspace_id, expiring)
    stand.clock.passes(seconds_later)
    await stand.cache.of_member(workspace_id, expiring)

    assert stand.monolith.times_asked_for(workspace_id, expiring) == calls


@pytest.mark.parametrize(
    ("seconds_later", "calls"),
    [
        pytest.param(9, 1, id="before the token expires"),
        pytest.param(10, 2, id="once the token expires"),
    ],
)
async def test_a_refusal_is_not_kept_past_the_expiry_of_the_token(
    stand: Stand, seconds_later: int, calls: int
) -> None:
    workspace_id = a_workspace_id()
    expiring = token_of(OWNER, expires_at=TEN_O_CLOCK + timedelta(seconds=10))

    await stand.cache.of_member(workspace_id, expiring)
    stand.clock.passes(seconds_later)
    await stand.cache.of_member(workspace_id, expiring)

    assert stand.monolith.times_asked_for(workspace_id, expiring) == calls


async def test_a_wall_clock_set_back_does_not_lengthen_a_kept_answer(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)

    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    stand.clock.passes(5 * 60)
    stand.clock.is_set_back(10 * 60)
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 2


async def test_an_answer_found_expired_is_forgotten_even_when_the_call_after_it_is_refused(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    logging_out = token_of(OWNER)
    await stand.cache.of_member(workspace_id, logging_out)
    stand.clock.passes(5 * 60)
    stand.monolith.refuses(logging_out)

    with pytest.raises(AccessTokenRefusedError):
        await stand.cache.of_member(workspace_id, logging_out)

    assert stand.cache.count_kept() == 0


async def test_a_token_the_monolith_refuses_is_not_kept_and_the_next_read_asks_again(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    logged_out = token_of(OWNER)
    stand.monolith.refuses(logged_out)

    for _ in range(2):
        with pytest.raises(AccessTokenRefusedError):
            await stand.cache.of_member(workspace_id, logged_out)

    assert stand.monolith.times_asked_for(workspace_id, logged_out) == 2
    assert stand.cache.count_kept() == 0
    assert stand.counted("misses_unanswered") == 0


async def test_a_token_refused_on_one_device_leaves_the_answer_kept_for_another(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    logged_out = token_of(OWNER)
    stand.monolith.refuses(logged_out)

    with pytest.raises(AccessTokenRefusedError):
        await stand.cache.of_member(workspace_id, logged_out)

    assert await stand.cache.of_member(workspace_id, OWNERS_TOKEN) == OWNERS_ACCESS
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 1


async def test_concurrent_misses_of_one_token_make_one_call_and_share_its_answer(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    released = stand.monolith.holds_calls()

    first = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    second = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    await stand.monolith.until_asked(times=1)
    released.set()

    assert list(await asyncio.gather(first, second)) == [OWNERS_ACCESS, OWNERS_ACCESS]
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 1


async def test_concurrent_misses_of_two_members_make_a_call_each(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    released = stand.monolith.holds_calls()

    owners = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    viewers = asyncio.create_task(stand.cache.of_member(workspace_id, VIEWERS_TOKEN))
    await stand.monolith.until_asked(times=2)
    released.set()

    assert list(await asyncio.gather(owners, viewers)) == [OWNERS_ACCESS, NOT_A_MEMBER]
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 1
    assert stand.monolith.times_asked_for(workspace_id, VIEWERS_TOKEN) == 1


async def test_a_call_that_fails_is_not_kept_and_the_next_read_asks_again(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    stand.monolith.fails()

    with pytest.raises(AccessUnknownError):
        await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    assert stand.cache.count_kept() == 0

    stand.monolith.answers_again()
    access = await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    assert access == OWNERS_ACCESS
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 2


async def test_every_read_waiting_for_a_call_that_fails_is_refused(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.fails()
    released = stand.monolith.holds_calls()

    first = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    second = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    await stand.monolith.until_asked(times=1)
    released.set()
    answers = await asyncio.gather(first, second, return_exceptions=True)

    assert [type(answer) for answer in answers] == [AccessUnknownError, AccessUnknownError]
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 1
    assert stand.counted("misses_unanswered") == 2


async def test_a_kept_answer_serves_while_the_monolith_is_down_until_it_expires(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    stand.monolith.fails()

    stand.clock.passes(5 * 60 - 1)
    assert await stand.cache.of_member(workspace_id, OWNERS_TOKEN) == OWNERS_ACCESS

    stand.clock.passes(1)
    with pytest.raises(AccessUnknownError):
        await stand.cache.of_member(workspace_id, OWNERS_TOKEN)


async def test_a_reader_that_leaves_does_not_end_the_call_for_the_others(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    released = stand.monolith.holds_calls()

    leaving = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    staying = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    await stand.monolith.until_asked(times=1)
    leaving.cancel()
    released.set()

    assert await staying == OWNERS_ACCESS
    assert leaving.cancelled()
    assert stand.monolith.cancelled_calls == 0
    assert stand.cache.count_kept() == 1


async def test_a_hit_and_a_miss_each_count_once(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)

    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    assert (stand.counted("hits"), stand.counted("misses")) == (1, 1)
    assert stand.counted("misses_unanswered") == 0


async def test_a_miss_the_monolith_does_not_answer_counts_once_as_unanswered(
    stand: Stand,
) -> None:
    stand.monolith.fails()

    with pytest.raises(AccessUnknownError):
        await stand.cache.of_member(a_workspace_id(), OWNERS_TOKEN)

    assert (stand.counted("hits"), stand.counted("misses")) == (0, 1)
    assert stand.counted("misses_unanswered") == 1


async def test_the_sweep_removes_the_expired_answers_at_a_tick(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    ticks = Ticks()

    async with stand.cache.running(ticks):
        await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
        await stand.cache.of_member(workspace_id, VIEWERS_TOKEN)
        stand.clock.passes(30)
        await ticks.tick()
        assert stand.cache.count_kept() == 1

        stand.clock.passes(5 * 60)
        await ticks.tick()
        assert stand.cache.count_kept() == 0


async def test_an_answer_not_yet_expired_is_kept_by_the_sweep(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    ticks = Ticks()

    async with stand.cache.running(ticks):
        await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
        stand.clock.passes(29)
        await ticks.tick()

        assert stand.cache.count_kept() == 1


async def test_the_end_of_running_stops_the_sweep_and_the_calls_and_waits_for_them(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.holds_calls()
    ticks = Ticks()

    async with stand.cache.running(ticks):
        reader = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
        await stand.monolith.until_asked(times=1)
        await ticks.until_awaited()

    assert not ticks.awaited
    assert stand.monolith.cancelled_calls == 1
    with pytest.raises(asyncio.CancelledError):
        await reader


async def test_forgetting_a_member_forgets_every_token_of_theirs_in_that_workspace_only(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    other_workspace_id = a_workspace_id()
    second_device = token_of(OWNER)
    for workspace in (workspace_id, other_workspace_id):
        stand.monolith.member_has(workspace, OWNER, OWNERS_ACCESS)
        stand.monolith.member_has(workspace, VIEWER, OWNERS_ACCESS)
        for token in (OWNERS_TOKEN, second_device, VIEWERS_TOKEN):
            await stand.cache.of_member(workspace, token)

    stand.cache.forget_member(workspace_id, OWNER)
    for workspace in (workspace_id, other_workspace_id):
        for token in (OWNERS_TOKEN, second_device, VIEWERS_TOKEN):
            await stand.cache.of_member(workspace, token)

    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 2
    assert stand.monolith.times_asked_for(workspace_id, second_device) == 2
    assert stand.monolith.times_asked_for(workspace_id, VIEWERS_TOKEN) == 1
    assert stand.monolith.times_asked_for(other_workspace_id, OWNERS_TOKEN) == 1


async def test_forgetting_a_token_forgets_it_in_every_workspace_and_no_other_token(
    stand: Stand,
) -> None:
    workspaces = [a_workspace_id(), a_workspace_id()]
    second_device = token_of(OWNER)
    for workspace in workspaces:
        stand.monolith.member_has(workspace, OWNER, OWNERS_ACCESS)
        for token in (OWNERS_TOKEN, second_device):
            await stand.cache.of_member(workspace, token)

    stand.cache.forget_token(OWNERS_TOKEN.jti)
    for workspace in workspaces:
        for token in (OWNERS_TOKEN, second_device):
            await stand.cache.of_member(workspace, token)

    for workspace in workspaces:
        assert stand.monolith.times_asked_for(workspace, OWNERS_TOKEN) == 2
        assert stand.monolith.times_asked_for(workspace, second_device) == 1


@pytest.mark.parametrize(
    "forgets",
    [
        pytest.param(
            lambda cache, workspace_id: [cache.forget_member(workspace_id, OWNER)] * 2,
            id="the same member twice",
        ),
        pytest.param(
            lambda cache, workspace_id: [
                cache.forget_token(OWNERS_TOKEN.jti),
                cache.forget_member(workspace_id, OWNER),
            ],
            id="a logout, then the membership's end",
        ),
        pytest.param(
            lambda cache, workspace_id: [
                cache.forget_member(workspace_id, OWNER),
                cache.forget_token(OWNERS_TOKEN.jti),
            ],
            id="the membership's end, then a logout",
        ),
    ],
)
async def test_forgetting_again_or_in_another_order_leaves_what_one_forget_leaves(
    stand: Stand, forgets: Callable[[AccessCache, UUID], object]
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    await stand.cache.of_member(workspace_id, VIEWERS_TOKEN)

    forgets(stand.cache, workspace_id)

    assert stand.cache.count_kept() == 1
    await stand.cache.of_member(workspace_id, VIEWERS_TOKEN)
    assert stand.monolith.times_asked_for(workspace_id, VIEWERS_TOKEN) == 1


@pytest.mark.parametrize(
    "forget",
    [
        pytest.param(
            lambda cache, workspace_id: cache.forget_member(workspace_id, OWNER), id="the member"
        ),
        pytest.param(lambda cache, _: cache.forget_token(OWNERS_TOKEN.jti), id="the token"),
        pytest.param(lambda cache, _: cache.empty_and_follow_signals(), id="everything"),
    ],
)
async def test_an_answer_asked_before_a_forget_reaches_the_waiting_reads_and_is_not_kept(
    stand: Stand, forget: Callable[[AccessCache, UUID], None]
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    released = stand.monolith.holds_calls()
    waiting = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    await stand.monolith.until_asked(times=1)

    forget(stand.cache, workspace_id)
    after_the_forget = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    await stand.monolith.until_asked(times=2)
    released.set()

    assert await waiting == OWNERS_ACCESS
    assert await after_the_forget == OWNERS_ACCESS
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 2
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)
    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 2


async def test_an_answer_asked_before_a_forget_of_someone_else_is_kept(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    released = stand.monolith.holds_calls()
    waiting = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
    await stand.monolith.until_asked(times=1)

    stand.cache.forget_member(workspace_id, VIEWER)
    stand.cache.forget_token(VIEWERS_TOKEN.jti)
    released.set()
    await waiting
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 1


@pytest.mark.parametrize(
    ("minutes_later", "calls"),
    [
        pytest.param(2 + 5 - 1 / 60, 1, id="within 5 minutes of the loss"),
        pytest.param(2 + 5, 2, id="5 minutes after the loss"),
    ],
)
async def test_losing_signals_cuts_a_kept_answer_to_5_minutes_from_the_loss(
    stand: Stand, minutes_later: float, calls: int
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    long_lived = token_of(OWNER, expires_at=TEN_O_CLOCK + timedelta(hours=1))
    stand.cache.empty_and_follow_signals()
    await stand.cache.of_member(workspace_id, long_lived)
    stand.clock.passes(2 * 60)

    stand.cache.keep_shorter_without_signals()
    stand.clock.passes((minutes_later - 2) * 60)
    await stand.cache.of_member(workspace_id, long_lived)

    assert stand.monolith.times_asked_for(workspace_id, long_lived) == calls


async def test_losing_signals_does_not_lengthen_an_answer_that_ends_sooner(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.cache.empty_and_follow_signals()
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    stand.cache.keep_shorter_without_signals()
    stand.clock.passes(30)
    await stand.cache.of_member(workspace_id, OWNERS_TOKEN)

    assert stand.monolith.times_asked_for(workspace_id, OWNERS_TOKEN) == 2


@pytest.mark.parametrize(
    ("seconds_later", "calls"),
    [
        pytest.param(5 * 60 - 1, 1, id="within 5 minutes"),
        pytest.param(5 * 60, 2, id="after 5 minutes"),
    ],
)
async def test_an_answer_kept_after_signals_are_lost_lives_5_minutes(
    stand: Stand, seconds_later: int, calls: int
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    long_lived = token_of(OWNER, expires_at=TEN_O_CLOCK + timedelta(hours=1))
    stand.cache.empty_and_follow_signals()
    stand.cache.keep_shorter_without_signals()

    await stand.cache.of_member(workspace_id, long_lived)
    stand.clock.passes(seconds_later)
    await stand.cache.of_member(workspace_id, long_lived)

    assert stand.monolith.times_asked_for(workspace_id, long_lived) == calls


async def test_following_signals_again_empties_what_is_kept_and_keeps_15_minutes_again(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    long_lived = token_of(OWNER, expires_at=TEN_O_CLOCK + timedelta(hours=1))
    stand.cache.empty_and_follow_signals()
    stand.cache.keep_shorter_without_signals()
    await stand.cache.of_member(workspace_id, long_lived)

    stand.cache.empty_and_follow_signals()

    assert stand.cache.count_kept() == 0
    await stand.cache.of_member(workspace_id, long_lived)
    stand.clock.passes(15 * 60 - 1)
    await stand.cache.of_member(workspace_id, long_lived)
    assert stand.monolith.times_asked_for(workspace_id, long_lived) == 2
    assert stand.counted("emptyings") == 2


async def test_the_end_of_running_stops_a_call_whose_answer_a_forget_left_unkept(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.holds_calls()

    async with stand.cache.running(Ticks()):
        reader = asyncio.create_task(stand.cache.of_member(workspace_id, OWNERS_TOKEN))
        await stand.monolith.until_asked(times=1)
        stand.cache.forget_token(OWNERS_TOKEN.jti)

    assert stand.monolith.cancelled_calls == 1
    with pytest.raises(asyncio.CancelledError):
        await reader
