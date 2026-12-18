import hashlib
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self
from uuid import UUID, uuid4

from transcript.domain.phrase import Phrase
from transcript.domain.recording import Language, Recording

WAITS_BEFORE_NEXT_ATTEMPT = (timedelta(seconds=30), timedelta(minutes=2))
"""How long a transcription waits after its first and its second failed attempt, sized to
a restart of the S3 storage or a short break of the network."""

MOST_ATTEMPTS = len(WAITS_BEFORE_NEXT_ATTEMPT) + 1
"""A transcription is tried this many times in all: once, then once after each wait; a
failure of the last attempt is final."""

WAIT_SPREAD = 0.2
"""Each wait is longer or shorter by up to this share, so that transcriptions that failed
together do not come back together."""


class TranscriptionStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


FINAL_STATUSES = frozenset({TranscriptionStatus.DONE, TranscriptionStatus.FAILED})


class TranscriptionIsFinalError(Exception):
    def __init__(self, transcription_id: UUID, status: TranscriptionStatus) -> None:
        super().__init__(f"transcription {transcription_id} is already {status}")


class TranscriptionNotQueuedError(Exception):
    def __init__(self, transcription_id: UUID, status: TranscriptionStatus) -> None:
        super().__init__(f"transcription {transcription_id} is {status}, not queued")


class TranscriptionNotProcessingError(Exception):
    def __init__(self, transcription_id: UUID, status: TranscriptionStatus) -> None:
        super().__init__(f"transcription {transcription_id} is {status}, not processing")


class AttemptNotDueError(Exception):
    def __init__(self, transcription_id: UUID, next_attempt_due_at: datetime) -> None:
        super().__init__(
            f"the next attempt at transcription {transcription_id} is due at {next_attempt_due_at}"
        )


class LeaseNotExpiredError(Exception):
    def __init__(self, transcription_id: UUID, lease_expires_at: datetime) -> None:
        super().__init__(
            f"the lease on transcription {transcription_id} runs until {lease_expires_at}"
        )


@dataclass(frozen=True, kw_only=True)
class Claim:
    """A worker's hold on a `processing` transcription: its id fences what the worker writes,
    so that a worker whose lease ran out cannot overwrite the next one's work."""

    id: UUID
    lease_expires_at: datetime


@dataclass(frozen=True, kw_only=True)
class RecognizedBy:
    """What recognized a transcript: the model, the revision of its weights, and the engine
    that ran it."""

    model: str
    revision: str
    engine: str


@dataclass(frozen=True, kw_only=True)
class Progress:
    """Where a transcription stands: its status, the attempts made so far, the claim of the
    one running, and, after a failed attempt, when the next one is due."""

    status: TranscriptionStatus
    attempts: int
    claim: Claim | None
    next_attempt_due_at: datetime | None = None


QUEUED_UNTRIED = Progress(status=TranscriptionStatus.QUEUED, attempts=0, claim=None)


class Transcription:
    """The job that turns a recording into a transcript; its status changes only through
    its transitions."""

    def __init__(
        self,
        *,
        transcription_id: UUID,
        recording: Recording,
        progress: Progress,
        handed_over_at: datetime | None,
    ) -> None:
        self._id = transcription_id
        self._recording = recording
        self._progress = progress
        self._handed_over_at = handed_over_at
        self._transcript_language: Language | None = None
        self._phrases: tuple[Phrase, ...] = ()
        self._finished_at: datetime | None = None
        self._recognized_by: RecognizedBy | None = None

    @classmethod
    def of(cls, recording: Recording) -> Self:
        """A new transcription of the recording: `queued`, or `failed` at once when no track
        is left to transcribe."""
        transcription = cls(
            transcription_id=uuid4(),
            recording=recording,
            progress=QUEUED_UNTRIED,
            handed_over_at=None,
        )
        if not recording.tracks:
            transcription._progress = replace(QUEUED_UNTRIED, status=TranscriptionStatus.FAILED)
        return transcription

    @property
    def id(self) -> UUID:
        return self._id

    @property
    def recording(self) -> Recording:
        return self._recording

    @property
    def progress(self) -> Progress:
        return self._progress

    @property
    def status(self) -> TranscriptionStatus:
        return self._progress.status

    @property
    def attempts(self) -> int:
        return self._progress.attempts

    @property
    def claim(self) -> Claim | None:
        return self._progress.claim

    @property
    def next_attempt_due_at(self) -> datetime | None:
        """When a `queued` transcription may be claimed again after a failed attempt; `None`
        when it may be claimed at once."""
        return self._progress.next_attempt_due_at

    @property
    def handed_over_at(self) -> datetime | None:
        """When Meet handed the recording over; `None` until the transcription is stored."""
        return self._handed_over_at

    @property
    def transcript_language(self) -> Language | None:
        return self._transcript_language

    @property
    def phrases(self) -> tuple[Phrase, ...]:
        return self._phrases

    @property
    def finished_at(self) -> datetime | None:
        """When the transcription turned `done` or `failed`; `None` before. One failed at the
        hand-over finished when it was handed over, which is known once it is stored."""
        return self._finished_at

    @property
    def recognized_by(self) -> RecognizedBy | None:
        return self._recognized_by

    def claim_for(self, *, now: datetime, lease: timedelta) -> Claim:
        """Take the transcription for one more attempt, held until `now + lease`; return the
        claim."""
        self._refuse_final()
        if self.status is not TranscriptionStatus.QUEUED:
            raise TranscriptionNotQueuedError(self._id, self.status)
        due_at = self.next_attempt_due_at
        if due_at is not None and now < due_at:
            raise AttemptNotDueError(self._id, due_at)
        claim = Claim(id=uuid4(), lease_expires_at=now + lease)
        self._progress = Progress(
            status=TranscriptionStatus.PROCESSING, attempts=self.attempts + 1, claim=claim
        )
        return claim

    def renew_lease(self, *, now: datetime, lease: timedelta) -> None:
        claim = self._processing_claim()
        self._progress = replace(self._progress, claim=replace(claim, lease_expires_at=now + lease))

    def finish(
        self,
        *,
        language: Language | None,
        phrases: tuple[Phrase, ...],
        recognized_by: RecognizedBy,
        now: datetime,
    ) -> None:
        """`done`, with the transcript's language, its phrases and the model that
        recognized them."""
        self._processing_claim()
        self._progress = replace(self._progress, status=TranscriptionStatus.DONE, claim=None)
        self._transcript_language = language
        self._phrases = phrases
        self._recognized_by = recognized_by
        self._finished_at = now

    def fail_attempt(self, *, now: datetime) -> None:
        """The attempt failed for a reason that may pass: `queued` again, due after a wait
        that grows with each attempt, or `failed` when it was the last attempt."""
        self._processing_claim()
        if self.attempts >= MOST_ATTEMPTS:
            self._progress = replace(self._progress, status=TranscriptionStatus.FAILED, claim=None)
            self._finished_at = now
            return
        self._progress = Progress(
            status=TranscriptionStatus.QUEUED,
            attempts=self.attempts,
            claim=None,
            next_attempt_due_at=now
            + wait_before_next_attempt(self._id, after_attempt=self.attempts),
        )

    def lease_ran_out(self, *, now: datetime) -> None:
        """The worker holding it stopped renewing: the attempt counts as failed."""
        claim = self._processing_claim()
        if now < claim.lease_expires_at:
            raise LeaseNotExpiredError(self._id, claim.lease_expires_at)
        self.fail_attempt(now=now)

    def release(self) -> None:
        """The worker gives it back unfinished, without a failure: `queued`, and the attempt
        does not count."""
        self._processing_claim()
        self._progress = Progress(
            status=TranscriptionStatus.QUEUED, attempts=self.attempts - 1, claim=None
        )

    def fail(self, *, now: datetime) -> None:
        self._refuse_final()
        self._progress = replace(
            self._progress, status=TranscriptionStatus.FAILED, claim=None, next_attempt_due_at=None
        )
        self._finished_at = now

    def _refuse_final(self) -> None:
        if self.status in FINAL_STATUSES:
            raise TranscriptionIsFinalError(self._id, self.status)

    def _processing_claim(self) -> Claim:
        self._refuse_final()
        claim = self._progress.claim
        if self.status is not TranscriptionStatus.PROCESSING or claim is None:
            raise TranscriptionNotProcessingError(self._id, self.status)
        return claim


def wait_before_next_attempt(transcription_id: UUID, *, after_attempt: int) -> timedelta:
    """Spread by the transcription's id: the same transcription waits the same, two
    transcriptions differ."""
    drawn = hashlib.sha256(f"{transcription_id}:{after_attempt}".encode()).digest()
    share = int.from_bytes(drawn[:8]) / 2**64
    return WAITS_BEFORE_NEXT_ATTEMPT[after_attempt - 1] * (1 + WAIT_SPREAD * (2 * share - 1))
