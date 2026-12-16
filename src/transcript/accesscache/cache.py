import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from prometheus_client import CollectorRegistry, Counter

from transcript.domain.access import (
    Access,
    AccessToken,
    AccessUnknownError,
    MemberAccess,
    Permission,
    TokenId,
)
from transcript.domain.recording import UserId
from transcript.monolith.access import can_be_a_workspace

logger = logging.getLogger(__name__)

ACCESS_IS_KEPT_WITHOUT_SIGNALS_FOR = timedelta(minutes=5)
ACCESS_IS_KEPT_WITH_SIGNALS_FOR = timedelta(minutes=15)
REFUSAL_IS_KEPT_FOR = timedelta(seconds=30)


@dataclass(frozen=True)
class _TokenIn:
    """What an answer is kept for: a member's token, as the browser sent it, in a workspace.
    A second device of the member has a token of its own, so its answer is asked for on its
    own, and a logged-out token never reuses another's (monolith 0045). The token's user and
    id come with it, so that a signal naming either finds it."""

    workspace_id: UUID
    token: str = field(repr=False)
    user_id: UserId = field(compare=False)
    jti: TokenId = field(compare=False, repr=False)

    def is_member(self, workspace_id: UUID, user_id: UserId) -> bool:
        return self.workspace_id == workspace_id and self.user_id == user_id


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
    not give, or a token it refused, is not kept. The monolith's signals make it forget a
    member or a token; while they are followed, an answer is kept longer."""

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
        # Calls whose answer a forget made stale: they still answer the reads waiting for
        # them, keep nothing, and are stopped with the others when running ends.
        self._stale_calls: set[asyncio.Task[MemberAccess]] = set()
        self._access_is_kept_for = ACCESS_IS_KEPT_WITHOUT_SIGNALS_FOR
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
        self._emptyings = Counter(
            "transcript_access_emptyings",
            "Times everything kept was forgotten, once signals were followed again",
            registry=registry,
        )

    async def of_member(self, workspace_id: UUID, token: AccessToken) -> MemberAccess:
        asked = _TokenIn(workspace_id, token.raw, token.user_id, token.jti)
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
            call.add_done_callback(self._stale_calls.discard)
            self._calls[asked] = call
        try:
            return await asyncio.shield(call)
        except AccessUnknownError:
            self._misses_unanswered.inc()
            raise

    def forget_member(self, workspace_id: UUID, user_id: UserId) -> None:
        """Forget every answer kept for the member in the workspace, whatever their token."""
        self._forget(lambda asked: asked.is_member(workspace_id, user_id))

    def forget_token(self, jti: TokenId) -> None:
        """Forget every answer kept for the token with this id, in every workspace."""
        self._forget(lambda asked: asked.jti == jti)

    def empty_and_follow_signals(self) -> None:
        """Forget everything, since signals may have been missed before they were followed,
        and from now on keep a member's access longer."""
        self._forget(lambda _: True)
        self._emptyings.inc()
        self._access_is_kept_for = ACCESS_IS_KEPT_WITH_SIGNALS_FOR

    def keep_shorter_without_signals(self) -> None:
        """Signals no longer arrive: nothing kept lives longer than it would without them,
        counted from now, and new answers are kept as long."""
        self._access_is_kept_for = ACCESS_IS_KEPT_WITHOUT_SIGNALS_FOR
        latest = self._monotonic_clock() + ACCESS_IS_KEPT_WITHOUT_SIGNALS_FOR.total_seconds()
        for asked, kept in self._answers.items():
            if kept.until > latest:
                self._answers[asked] = _KeptAnswer(access=kept.access, until=latest)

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
            stopped = [sweep, *self._calls.values(), *self._stale_calls]
            for task in stopped:
                task.cancel()
            await asyncio.gather(*stopped, return_exceptions=True)

    def _forget(self, names: Callable[[_TokenIn], bool]) -> None:
        for asked in [asked for asked in self._answers if names(asked)]:
            del self._answers[asked]
        for asked in [asked for asked in self._calls if names(asked)]:
            self._stale_calls.add(self._calls.pop(asked))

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
            # A forget took this call out of `_calls`, and a read after it may have started
            # another for the same token.
            stale = self._calls.get(asked) is not asyncio.current_task()
            if not stale:
                del self._calls[asked]

        if stale:
            logger.info(
                "an answer asked before a signal named its member or token is not kept",
                extra={"workspace_id": str(asked.workspace_id), "user_id": asked.user_id},
            )
            return access
        # An id the monolith cannot have is refused without a call, so keeping its refusal
        # saves nothing and would let made-up ids fill the memory.
        if not access.permissions and not can_be_a_workspace(asked.workspace_id):
            return access
        lifetime = REFUSAL_IS_KEPT_FOR
        # Without `view` no other permission lets a reader in, so such an answer is a
        # refusal for Transcript.
        if access.allows(Permission.VIEW):
            lifetime = self._access_is_kept_for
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
