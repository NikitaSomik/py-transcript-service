import asyncio
import uuid
from collections import Counter
from collections.abc import Callable
from uuid import UUID

import pytest
from prometheus_client import CollectorRegistry

from tests.monolith import a_workspace_id
from transcript.accesscache.cache import AccessCache
from transcript.domain.access import AccessUnknownError, MemberAccess
from transcript.domain.recording import UserId

pytestmark = pytest.mark.anyio

OWNER = UserId(7)
VIEWER = UserId(8)
OWNERS_ACCESS = MemberAccess(permissions=frozenset({"view", "host_meetings"}))
NOT_A_MEMBER = MemberAccess(permissions=frozenset())
# A test that waits for what never happens fails instead of hanging the run.
WAITS_AT_MOST_SECONDS = 2.0


class Clock:
    def __init__(self) -> None:
        self._now = 1000.0

    def now(self) -> float:
        return self._now

    def passes(self, seconds: float) -> None:
        self._now += seconds


class FakeAccess:
    """The monolith behind the `Access` protocol: a user is not a member until told
    otherwise. It counts its calls and, while held, keeps every call waiting until released."""

    def __init__(self) -> None:
        self._members: dict[tuple[UUID, UserId], MemberAccess] = {}
        self._failing = False
        self._held: asyncio.Event | None = None
        self._calls: Counter[tuple[UUID, UserId]] = Counter()
        self._asked = asyncio.Condition()
        self.cancelled_calls = 0

    async def of_member(self, workspace_id: UUID, user_id: UserId) -> MemberAccess:
        async with self._asked:
            self._calls[workspace_id, user_id] += 1
            self._asked.notify_all()
        if self._held is not None:
            try:
                await self._held.wait()
            except asyncio.CancelledError:
                self.cancelled_calls += 1
                raise
        if self._failing:
            raise AccessUnknownError(
                workspace_id=workspace_id, user_id=user_id, waited_seconds=0.0, cause="answered 500"
            )
        return self._members.get((workspace_id, user_id), NOT_A_MEMBER)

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

    def times_asked_for(self, workspace_id: UUID, user_id: UserId) -> int:
        return self._calls[workspace_id, user_id]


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
        self.cache = AccessCache(self.monolith, now=self.clock.now, registry=self.registry)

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
async def test_a_members_access_is_kept_5_minutes(
    stand: Stand, seconds_later: int, calls: int
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)

    await stand.cache.of_member(workspace_id, OWNER)
    stand.clock.passes(seconds_later)
    access = await stand.cache.of_member(workspace_id, OWNER)

    assert access == OWNERS_ACCESS
    assert stand.monolith.times_asked_for(workspace_id, OWNER) == calls


async def test_a_member_without_view_is_kept_as_long_as_any_member(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(
        workspace_id, VIEWER, MemberAccess(permissions=frozenset({"host_meetings"}))
    )

    await stand.cache.of_member(workspace_id, VIEWER)
    stand.clock.passes(5 * 60 - 1)
    await stand.cache.of_member(workspace_id, VIEWER)

    assert stand.monolith.times_asked_for(workspace_id, VIEWER) == 1


@pytest.mark.parametrize(
    ("seconds_later", "calls"),
    [
        pytest.param(29, 1, id="within 30 seconds"),
        pytest.param(30, 2, id="after 30 seconds"),
    ],
)
async def test_a_refusal_is_kept_30_seconds(stand: Stand, seconds_later: int, calls: int) -> None:
    workspace_id = a_workspace_id()

    await stand.cache.of_member(workspace_id, OWNER)
    stand.clock.passes(seconds_later)
    access = await stand.cache.of_member(workspace_id, OWNER)

    assert access == NOT_A_MEMBER
    assert stand.monolith.times_asked_for(workspace_id, OWNER) == calls


async def test_a_refusal_of_a_workspace_id_the_monolith_cannot_have_is_not_kept(
    stand: Stand,
) -> None:
    workspace_id = uuid.uuid4()

    await stand.cache.of_member(workspace_id, OWNER)
    access = await stand.cache.of_member(workspace_id, OWNER)

    assert access == NOT_A_MEMBER
    assert stand.monolith.times_asked_for(workspace_id, OWNER) == 2
    assert stand.cache.count_kept() == 0


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(lambda workspace_id: (workspace_id, VIEWER), id="another member"),
        pytest.param(lambda _: (a_workspace_id(), OWNER), id="another workspace"),
    ],
)
async def test_another_member_or_workspace_is_asked_for_on_its_own(
    stand: Stand, other: Callable[[UUID], tuple[UUID, UserId]]
) -> None:
    workspace_id = a_workspace_id()
    other_workspace_id, other_user_id = other(workspace_id)
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)

    await stand.cache.of_member(workspace_id, OWNER)
    access = await stand.cache.of_member(other_workspace_id, other_user_id)

    assert access == NOT_A_MEMBER
    assert stand.monolith.times_asked_for(other_workspace_id, other_user_id) == 1


async def test_concurrent_misses_of_one_member_make_one_call_and_share_its_answer(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    released = stand.monolith.holds_calls()

    first = asyncio.create_task(stand.cache.of_member(workspace_id, OWNER))
    second = asyncio.create_task(stand.cache.of_member(workspace_id, OWNER))
    await stand.monolith.until_asked(times=1)
    released.set()

    assert list(await asyncio.gather(first, second)) == [OWNERS_ACCESS, OWNERS_ACCESS]
    assert stand.monolith.times_asked_for(workspace_id, OWNER) == 1


async def test_concurrent_misses_of_two_members_make_a_call_each(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    released = stand.monolith.holds_calls()

    owners = asyncio.create_task(stand.cache.of_member(workspace_id, OWNER))
    viewers = asyncio.create_task(stand.cache.of_member(workspace_id, VIEWER))
    await stand.monolith.until_asked(times=2)
    released.set()

    assert list(await asyncio.gather(owners, viewers)) == [OWNERS_ACCESS, NOT_A_MEMBER]
    assert stand.monolith.times_asked_for(workspace_id, OWNER) == 1
    assert stand.monolith.times_asked_for(workspace_id, VIEWER) == 1


async def test_a_call_that_fails_is_not_kept_and_the_next_read_asks_again(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    stand.monolith.fails()

    with pytest.raises(AccessUnknownError):
        await stand.cache.of_member(workspace_id, OWNER)
    assert stand.cache.count_kept() == 0

    stand.monolith.answers_again()
    access = await stand.cache.of_member(workspace_id, OWNER)

    assert access == OWNERS_ACCESS
    assert stand.monolith.times_asked_for(workspace_id, OWNER) == 2


async def test_every_read_waiting_for_a_call_that_fails_is_refused(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.fails()
    released = stand.monolith.holds_calls()

    first = asyncio.create_task(stand.cache.of_member(workspace_id, OWNER))
    second = asyncio.create_task(stand.cache.of_member(workspace_id, OWNER))
    await stand.monolith.until_asked(times=1)
    released.set()
    answers = await asyncio.gather(first, second, return_exceptions=True)

    assert [type(answer) for answer in answers] == [AccessUnknownError, AccessUnknownError]
    assert stand.monolith.times_asked_for(workspace_id, OWNER) == 1
    assert stand.counted("misses_unanswered") == 2


async def test_a_kept_answer_serves_while_the_monolith_is_down_until_it_expires(
    stand: Stand,
) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    await stand.cache.of_member(workspace_id, OWNER)
    stand.monolith.fails()

    stand.clock.passes(5 * 60 - 1)
    assert await stand.cache.of_member(workspace_id, OWNER) == OWNERS_ACCESS

    stand.clock.passes(1)
    with pytest.raises(AccessUnknownError):
        await stand.cache.of_member(workspace_id, OWNER)


async def test_a_reader_that_leaves_does_not_end_the_call_for_the_others(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    released = stand.monolith.holds_calls()

    leaving = asyncio.create_task(stand.cache.of_member(workspace_id, OWNER))
    staying = asyncio.create_task(stand.cache.of_member(workspace_id, OWNER))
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

    await stand.cache.of_member(workspace_id, OWNER)
    await stand.cache.of_member(workspace_id, OWNER)

    assert (stand.counted("hits"), stand.counted("misses")) == (1, 1)
    assert stand.counted("misses_unanswered") == 0


async def test_a_miss_the_monolith_does_not_answer_counts_once_as_unanswered(
    stand: Stand,
) -> None:
    stand.monolith.fails()

    with pytest.raises(AccessUnknownError):
        await stand.cache.of_member(a_workspace_id(), OWNER)

    assert (stand.counted("hits"), stand.counted("misses")) == (0, 1)
    assert stand.counted("misses_unanswered") == 1


async def test_the_sweep_removes_the_expired_answers_at_a_tick(stand: Stand) -> None:
    workspace_id = a_workspace_id()
    stand.monolith.member_has(workspace_id, OWNER, OWNERS_ACCESS)
    ticks = Ticks()

    async with stand.cache.running(ticks):
        await stand.cache.of_member(workspace_id, OWNER)
        await stand.cache.of_member(workspace_id, VIEWER)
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
        await stand.cache.of_member(workspace_id, OWNER)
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
        reader = asyncio.create_task(stand.cache.of_member(workspace_id, OWNER))
        await stand.monolith.until_asked(times=1)
        await ticks.until_awaited()

    assert not ticks.awaited
    assert stand.monolith.cancelled_calls == 1
    with pytest.raises(asyncio.CancelledError):
        await reader
