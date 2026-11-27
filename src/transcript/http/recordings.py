import hmac
from dataclasses import dataclass
from datetime import datetime
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, AwareDatetime, BeforeValidator, ConfigDict, Field, Strict
from pydantic_core import PydanticCustomError

from transcript.domain.recording import Language, Recording, Track, UserId
from transcript.domain.take_recording import TakeRecording
from transcript.http.jsonapi import error_documents

CANONICAL_UUID_LENGTH = 36
HIGHEST_USER_ID = 2**63 - 1


def _a_string(value: object) -> object:
    """A date or an id arrives as a JSON string; a number is not read as one."""
    if value is None:
        return value
    if not isinstance(value, str):
        raise PydanticCustomError("string_type", "Input should be a valid string")
    if value == "":
        raise PydanticCustomError("blank", "Input should not be blank")
    return value


def _a_canonical_uuid(value: object) -> object:
    """Only the 8-4-4-4-12 form, as the monolith takes it; Pydantic also reads bare hex,
    braces and a URN."""
    value = _a_string(value)
    if isinstance(value, str) and len(value) != CANONICAL_UUID_LENGTH:
        raise PydanticCustomError("uuid_parsing", "Input should be a valid UUID")
    return value


def _an_iso_8601_timestamp(value: object) -> object:
    """Pydantic would also read a string of digits as seconds since 1970."""
    value = _a_string(value)
    if isinstance(value, str):
        try:
            datetime.fromisoformat(value)
        except ValueError as malformed:
            raise PydanticCustomError(
                "datetime_parsing", "Input should be a datetime"
            ) from malformed
    return value


type Id = Annotated[UUID, BeforeValidator(_a_canonical_uuid)]


def _within_a_bigint(value: int) -> int:
    """The top is checked here, not with `le`: FastAPI writes a schema's bounds as floats,
    and 2^63-1 as a float is 2^63."""
    if value > HIGHEST_USER_ID:
        raise PydanticCustomError("less_than_equal", "Input should fit in 64 bits")
    return value


type PositiveUserId = Annotated[
    UserId,
    Strict(),
    Field(gt=0, json_schema_extra={"format": "int64"}),
    AfterValidator(_within_a_bigint),
]


@dataclass(frozen=True, kw_only=True)
class TrackBody:
    user_id: PositiveUserId
    # PostgreSQL's text holds no NUL character.
    key: Annotated[str, Field(min_length=1, pattern=r"^[^\x00]*$")]
    started_at: Annotated[AwareDatetime, BeforeValidator(_an_iso_8601_timestamp)]


@dataclass(frozen=True, kw_only=True)
class RecordingBody:
    """The recording of a meeting as Meet hands it over; fields Transcript does not know are
    ignored, as the monolith ignores them."""

    __pydantic_config__ = ConfigDict(
        json_schema_extra={
            "anyOf": [
                {"properties": {"tracks": {"minItems": 1}}},
                {"properties": {"lost_user_ids": {"minItems": 1}}},
            ]
        }
    )

    meeting_id: Id
    workspace_id: Id
    language: Language | None = None
    tracks: list[TrackBody]
    lost_user_ids: list[PositiveUserId]

    def recording(self) -> Recording:
        return Recording(
            meeting_id=self.meeting_id,
            workspace_id=self.workspace_id,
            language=self.language,
            tracks=tuple(
                Track(user_id=track.user_id, key=track.key, started_at=track.started_at)
                for track in self.tracks
            ),
            lost_user_ids=frozenset(self.lost_user_ids),
        )


def recordings_router(*, take_recording: TakeRecording, recordings_token: str) -> APIRouter:
    router = APIRouter()
    bearer = HTTPBearer(
        auto_error=False,
        scheme_name="RecordingsToken",
        description="The token Meet and Transcript share, `RECORDINGS_TOKEN`.",
    )

    async def sent_by_meet(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        if credentials is None or not hmac.compare_digest(
            credentials.credentials.encode(), recordings_token.encode()
        ):
            raise HTTPException(HTTPStatus.UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"})

    @router.post(
        "/internal/v1/recordings",
        summary="Hand over the recording of a meeting",
        description=(
            "Meet hands over a meeting's recording once the meeting has ended. The first"
            " hand-over queues its transcription; the same meeting again changes nothing."
            " A recording with no track left is a transcription failed at once."
        ),
        status_code=HTTPStatus.ACCEPTED,
        response_class=Response,
        responses={
            HTTPStatus.ACCEPTED.value: {"description": "Queued, or handed over before"},
            **error_documents(
                HTTPStatus.BAD_REQUEST,
                HTTPStatus.UNAUTHORIZED,
                HTTPStatus.CONTENT_TOO_LARGE,
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                HTTPStatus.UNPROCESSABLE_CONTENT,
                HTTPStatus.SERVICE_UNAVAILABLE,
            ),
        },
        dependencies=[Depends(sent_by_meet)],
    )
    async def hand_over(body: RecordingBody) -> Response:
        await take_recording.handle(body.recording())
        return Response(status_code=HTTPStatus.ACCEPTED)

    return router
