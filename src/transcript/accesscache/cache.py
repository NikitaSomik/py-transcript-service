import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from prometheus_client import CollectorRegistry, Counter

from transcript.domain.access import Access, AccessToken, AccessUnknownError, MemberAccess
from transcript.monolith.access import can_be_a_workspace

MEMBER_ACCESS_IS_KEPT_FOR = timedelta(minutes=5)
REFUSAL_IS_KEPT_FOR = timedelta(seconds=30)


@dataclass(frozen=True)
class _TokenIn:
    """What an answer is kept for: a member's token, as the browser sent it, in a workspace.
    A second device of the member has a token of its own, so its answer is asked for on its
    own, and a logged-out token never reuses another's (monolith 0045)."""

    workspace_id: UUID
    token: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class _KeptAnswer:
    access: MemberAccess
    # On the monotonic clock: setting the wall clock back neither lengthens an answer nor
    # brings back one that expired.
    until: float


class AccessCache:
    """An `Access` in front of another one, the monolith's: it keeps the monolith's answers
    per access token and workspace for minutes, never past the token's expiry, and asks once
    for every read that misses the same token at the same time. An answer the monolith did
    not give, or a token it refused, is not kept."""

    def __init__(
        self,
        monolith: Access,
        *,
        wall_clock: Callable[[], datetime],
        monotonic_clock: Callable[[], float],
        registry: CollectorRegistry,
    ) -> None:
        self._monolith = monolith
        self._wall_clock = wall_clock
        self._monotonic_clock = monotonic_clock
        self._answers: dict[_TokenIn, _KeptAnswer] = {}
        self._calls: dict[_TokenIn, asyncio.Task[MemberAccess]] = {}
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

    async def of_member(self, workspace_id: UUID, token: AccessToken) -> MemberAccess:
        asked = _TokenIn(workspace_id, token.raw)
        kept = self._find_kept(asked)
        if kept is not None:
            self._hits.inc()
            return kept

        self._misses.inc()
        call = self._calls.get(asked)
        if call is None:
            # The call answers every read waiting for it, so it runs as a task of its own:
            # the read that started it leaving does not end it for the others.
            call = asyncio.create_task(self._ask_and_keep(asked, token))
            self._calls[asked] = call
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

    def _find_kept(self, asked: _TokenIn) -> MemberAccess | None:
        kept = self._answers.get(asked)
        if kept is None:
            return None
        if kept.until <= self._monotonic_clock():
            del self._answers[asked]
            return None
        return kept.access

    async def _ask_and_keep(self, asked: _TokenIn, token: AccessToken) -> MemberAccess:
        try:
            access = await self._monolith.of_member(asked.workspace_id, token)
        finally:
            del self._calls[asked]

        # An id the monolith cannot have is refused without a call, so keeping its refusal
        # saves nothing and would let made-up ids fill the memory.
        if not access.permissions and not can_be_a_workspace(asked.workspace_id):
            return access
        lifetime = REFUSAL_IS_KEPT_FOR
        if access.permissions:
            lifetime = MEMBER_ACCESS_IS_KEPT_FOR
        # The token's expiry is a moment on the wall clock, read once to cap the lifetime.
        lifetime = min(lifetime, token.expires_at - self._wall_clock())
        until = self._monotonic_clock() + lifetime.total_seconds()
        self._answers[asked] = _KeptAnswer(access=access, until=until)
        return access

    async def _sweep_at_every(self, ticks: AsyncIterator[None]) -> None:
        async for _ in ticks:
            now = self._monotonic_clock()
            expired = [asked for asked, kept in self._answers.items() if kept.until <= now]
            for asked in expired:
                del self._answers[asked]


async def ticks_every(seconds: float) -> AsyncIterator[None]:
    while True:
        await asyncio.sleep(seconds)
        yield None
