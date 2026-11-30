from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self
from uuid import UUID, uuid4

from transcript.domain.phrase import Phrase
from transcript.domain.recording import Language, Recording

MOST_ATTEMPTS = 3
"""A transcription is tried this many times in all; a failure of the last attempt is final."""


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
    """Where a transcription stands: its status, the attempts made so far, and the claim of
    the one running."""

    status: TranscriptionStatus
    attempts: int
    claim: Claim | None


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
            transcription.fail()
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

    def fail_attempt(self) -> None:
        """The attempt failed for a reason that may pass: `queued` again, or `failed` when it
        was the last attempt."""
        self._processing_claim()
        status = TranscriptionStatus.QUEUED
        if self.attempts >= MOST_ATTEMPTS:
            status = TranscriptionStatus.FAILED
        self._progress = replace(self._progress, status=status, claim=None)

    def lease_ran_out(self, *, now: datetime) -> None:
        """The worker holding it stopped renewing: the attempt counts as failed."""
        claim = self._processing_claim()
        if now < claim.lease_expires_at:
            raise LeaseNotExpiredError(self._id, claim.lease_expires_at)
        self.fail_attempt()

    def release(self) -> None:
        """The worker gives it back unfinished, without a failure: `queued`, and the attempt
        does not count."""
        self._processing_claim()
        self._progress = Progress(
            status=TranscriptionStatus.QUEUED, attempts=self.attempts - 1, claim=None
        )

    def fail(self) -> None:
        self._refuse_final()
        self._progress = replace(self._progress, status=TranscriptionStatus.FAILED, claim=None)

    def _refuse_final(self) -> None:
        if self.status in FINAL_STATUSES:
            raise TranscriptionIsFinalError(self._id, self.status)

    def _processing_claim(self) -> Claim:
        self._refuse_final()
        claim = self._progress.claim
        if self.status is not TranscriptionStatus.PROCESSING or claim is None:
            raise TranscriptionNotProcessingError(self._id, self.status)
        return claim
