from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Literal, TypedDict
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from fastapi.security import APIKeyCookie
from pydantic import Field

from transcript.accesstoken.verifier import AccessTokenVerifier, InvalidAccessTokenError
from transcript.domain.access import AccessToken
from transcript.domain.phrase import Phrase
from transcript.domain.read_transcript import ReadTranscript
from transcript.domain.recording import Language
from transcript.domain.transcript import Transcript
from transcript.domain.transcription import TranscriptionStatus
from transcript.http.jsonapi import JsonApiObject, JsonApiResponse, error_documents

type DateTime = Annotated[str, Field(json_schema_extra={"format": "date-time"})]


class PhraseAttributes(TypedDict):
    user_id: Annotated[int, Field(json_schema_extra={"format": "int64"})]
    started_at: DateTime
    ended_at: DateTime
    text: str


class TranscriptAttributes(TypedDict):
    status: TranscriptionStatus
    language: Language | None
    lost_user_ids: list[Annotated[int, Field(json_schema_extra={"format": "int64"})]]
    phrases: list[PhraseAttributes]
    created_at: DateTime
    finished_at: DateTime | None


class ResourceIdentifier(TypedDict):
    type: str
    id: str


class Relationship(TypedDict):
    data: ResourceIdentifier


class TranscriptRelationships(TypedDict):
    meeting: Relationship


class ResourceLinks(TypedDict):
    self: str


class TranscriptResource(TypedDict):
    type: Literal["transcripts"]
    id: str
    attributes: TranscriptAttributes
    relationships: TranscriptRelationships
    links: ResourceLinks


class TranscriptDocument(TypedDict):
    jsonapi: JsonApiObject
    data: TranscriptResource


def transcripts_router(
    *, read_transcript: ReadTranscript, access_tokens: AccessTokenVerifier
) -> APIRouter:
    router = APIRouter()
    cookie = APIKeyCookie(
        name="access_token",
        auto_error=False,
        scheme_name="AccessToken",
        description="The monolith's access token, which it sets when the user signs in.",
    )

    async def verified_token(token: Annotated[str | None, Depends(cookie)]) -> AccessToken:
        if token is None:
            raise HTTPException(HTTPStatus.UNAUTHORIZED)
        try:
            return access_tokens.verify(token)
        except InvalidAccessTokenError as invalid:
            raise HTTPException(HTTPStatus.UNAUTHORIZED) from invalid

    @router.get(
        "/api/v1/meetings/{meeting_id}/transcript",
        summary="Read the transcript of a meeting",
        description=(
            "A member who may `view` the meeting's workspace reads its transcript: the status"
            " of its transcription, the users whose audio was lost and, once it is `done`, its"
            " language and its phrases in the order they started. A meeting without a"
            " transcript and one outside the user's reach are both `404`."
        ),
        response_class=JsonApiResponse,
        responses={
            HTTPStatus.OK.value: {"description": "The transcript"},
            **error_documents(
                HTTPStatus.UNAUTHORIZED, HTTPStatus.NOT_FOUND, HTTPStatus.SERVICE_UNAVAILABLE
            ),
        },
    )
    async def read(
        meeting_id: Annotated[
            str,
            Path(
                description="The meeting's id, a UUID in lower case",
                json_schema_extra={"format": "uuid"},
            ),
        ],
        token: Annotated[AccessToken, Depends(verified_token)],
        response: Response,
    ) -> TranscriptDocument:
        transcript = await read_transcript.handle(token=token, meeting_id=_a_meeting_id(meeting_id))
        # What one member may read is not for a cache between them and the next reader:
        # the cookie that decides it is no signal to a proxy.
        response.headers["Cache-Control"] = "no-store"
        return _document_of(transcript)

    return router


def _a_meeting_id(sent: str) -> UUID:
    """Only the canonical form names a meeting, in lower case, as in the monolith's and
    Meet's routes: `UUID()` also reads capitals, braces, a URN and hyphens anywhere."""
    try:
        meeting_id = UUID(sent)
    except ValueError as not_one:
        raise HTTPException(HTTPStatus.NOT_FOUND) from not_one
    if str(meeting_id) != sent:
        raise HTTPException(HTTPStatus.NOT_FOUND)
    return meeting_id


def _in_the_monoliths_format(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _phrase_attributes(phrase: Phrase) -> PhraseAttributes:
    """A phrase's times keep their milliseconds: phrases a second apart are common."""
    return PhraseAttributes(
        user_id=phrase.user_id,
        started_at=phrase.started_at.astimezone(UTC).isoformat(timespec="milliseconds"),
        ended_at=phrase.ended_at.astimezone(UTC).isoformat(timespec="milliseconds"),
        text=phrase.text,
    )


def _document_of(transcript: Transcript) -> TranscriptDocument:
    finished_at = None
    if transcript.finished_at is not None:
        finished_at = _in_the_monoliths_format(transcript.finished_at)
    return TranscriptDocument(
        jsonapi=JsonApiObject(version="1.1"),
        data=TranscriptResource(
            type="transcripts",
            id=str(transcript.id),
            attributes=TranscriptAttributes(
                status=transcript.status,
                language=transcript.language,
                lost_user_ids=sorted(transcript.lost_user_ids),
                phrases=[_phrase_attributes(phrase) for phrase in transcript.phrases],
                created_at=_in_the_monoliths_format(transcript.created_at),
                finished_at=finished_at,
            ),
            relationships=TranscriptRelationships(
                meeting=Relationship(
                    data=ResourceIdentifier(type="meetings", id=str(transcript.meeting_id))
                )
            ),
            links=ResourceLinks(self=f"/api/v1/meetings/{transcript.meeting_id}/transcript"),
        ),
    )
