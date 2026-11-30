import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from prometheus_client import CollectorRegistry, Counter

from transcript.domain.access import Access, AccessUnknownError, MemberAccess
from transcript.domain.recording import UserId
from transcript.monolith.access import can_be_a_workspace

MEMBER_ACCESS_IS_KEPT_FOR_SECONDS = 5 * 60
REFUSAL_IS_KEPT_FOR_SECONDS = 30


@dataclass(frozen=True)
class _Member:
    workspace_id: UUID
    user_id: UserId


@dataclass(frozen=True, kw_only=True)
class _KeptAnswer:
    access: MemberAccess
    until: float


class AccessCache:
    """An `Access` in front of another one, the monolith's: it keeps the monolith's answers
    for minutes and asks once for every read that misses the same member at the same time.
    An answer the monolith did not give is not kept."""

    def __init__(
        self, monolith: Access, *, now: Callable[[], float], registry: CollectorRegistry
    ) -> None:
        self._monolith = monolith
        self._now = now
        self._answers: dict[_Member, _KeptAnswer] = {}
        self._calls: dict[_Member, asyncio.Task[MemberAccess]] = {}
        self._hits = Counter(
            "transcript_access_hits",
            "Reads of a member's access answered from what is kept",
            registry=registry,
        )
        self._misses = Counter(
            "transcript_access_misses",
            "Reads of a member's access that waited for the monolith",
            registry=registry,
        )
        self._misses_unanswered = Counter(
            "transcript_access_misses_unanswered",
            "Reads of a member's access that waited for the monolith and got no answer",
            registry=registry,
        )

    async def of_member(self, workspace_id: UUID, user_id: UserId) -> MemberAccess:
        member = _Member(workspace_id, user_id)
        kept = self._find_kept(member)
        if kept is not None:
            self._hits.inc()
            return kept

        self._misses.inc()
        call = self._calls.get(member)
        if call is None:
            # The call answers every read waiting for it, so it runs as a task of its own:
            # the read that started it leaving does not end it for the others.
            call = asyncio.create_task(self._ask_and_keep(member))
            self._calls[member] = call
        try:
            return await asyncio.shield(call)
        except AccessUnknownError:
            self._misses_unanswered.inc()
            raise

    def count_kept(self) -> int:
        return len(self._answers)

    @asynccontextmanager
    async def running(self, ticks: AsyncIterator[None]) -> AsyncIterator[None]:
        """Sweep the expired answers at every tick while the block runs; when it ends, stop
        the sweep and the calls still asking the monolith, and wait for them."""
        sweep = asyncio.create_task(self._sweep_at_every(ticks))
        try:
            yield
        finally:
            stopped = [sweep, *self._calls.values()]
            for task in stopped:
                task.cancel()
            await asyncio.gather(*stopped, return_exceptions=True)

    def _find_kept(self, member: _Member) -> MemberAccess | None:
        kept = self._answers.get(member)
        if kept is None or kept.until <= self._now():
            return None
        return kept.access

    async def _ask_and_keep(self, member: _Member) -> MemberAccess:
        try:
            access = await self._monolith.of_member(member.workspace_id, member.user_id)
        finally:
            del self._calls[member]

        # An id the monolith cannot have is refused without a call, so keeping its refusal
        # saves nothing and would let made-up ids fill the memory.
        if not access.permissions and not can_be_a_workspace(member.workspace_id):
            return access
        lifetime = REFUSAL_IS_KEPT_FOR_SECONDS
        if access.permissions:
            lifetime = MEMBER_ACCESS_IS_KEPT_FOR_SECONDS
        self._answers[member] = _KeptAnswer(access=access, until=self._now() + lifetime)
        return access

    async def _sweep_at_every(self, ticks: AsyncIterator[None]) -> None:
        async for _ in ticks:
            now = self._now()
            expired = [member for member, kept in self._answers.items() if kept.until <= now]
            for member in expired:
                del self._answers[member]


async def ticks_every(seconds: float) -> AsyncIterator[None]:
    while True:
        await asyncio.sleep(seconds)
        yield None
