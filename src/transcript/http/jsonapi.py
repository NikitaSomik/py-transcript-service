"""The one place where a refusal becomes a status and the JSON:API error document the
client reads, in the monolith's format."""

import logging
from collections.abc import Sequence
from http import HTTPStatus
from typing import NotRequired, TypedDict

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from transcript.domain.access import AccessTokenRefusedError, AccessUnknownError
from transcript.domain.read_transcript import TranscriptNotFoundError, TranscriptsUnavailableError
from transcript.domain.recording import EmptyRecordingError
from transcript.domain.take_recording import TranscriptionsUnavailableError

logger = logging.getLogger(__name__)

JSON_API_MEDIA_TYPE = "application/vnd.api+json"


class JsonApiResponse(JSONResponse):
    media_type = JSON_API_MEDIA_TYPE


class ErrorSource(TypedDict, total=False):
    """What in the request an error is about: a value of the body, by its JSON Pointer, or
    a header."""

    pointer: str
    header: str


class ErrorObject(TypedDict):
    status: str
    detail: str
    source: NotRequired[ErrorSource]


class JsonApiObject(TypedDict):
    version: str


class ErrorDocument(TypedDict):
    jsonapi: JsonApiObject
    errors: list[ErrorObject]


# What the monolith's validator says for each kind of value it refuses.
_DETAIL_OF_A_REFUSED_VALUE = {
    "missing": "This value should not be blank.",
    "blank": "This value should not be blank.",
    "string_too_short": "This value should not be blank.",
    "string_type": "This value should be of type string.",
    "uuid_parsing": "This value is not a valid UUID.",
    "int_type": "This value should be of type int.",
    # Only a user id has a top, a 64-bit integer: a number past it is no int to PHP either.
    "less_than_equal": "This value should be of type int.",
    "greater_than": "This value should be positive.",
    "datetime_from_date_parsing": "This value is not a valid datetime.",
    "datetime_parsing": "This value is not a valid datetime.",
    "timezone_aware": "This value is not a valid datetime.",
    "enum": "The value you selected is not a valid choice.",
    "list_type": "This value should be of type array.",
    "dataclass_type": "This value should be of type object.",
}
_DETAIL_OF_ANY_OTHER_REFUSED_VALUE = "This value is not valid."

_DETAIL_OF_A_STATUS = {
    HTTPStatus.BAD_REQUEST: "Bad Request.",
    HTTPStatus.UNAUTHORIZED: "Unauthorized.",
    HTTPStatus.NOT_FOUND: "Not Found.",
    HTTPStatus.METHOD_NOT_ALLOWED: "Method Not Allowed.",
    HTTPStatus.CONTENT_TOO_LARGE: "Content Too Large.",
    HTTPStatus.SERVICE_UNAVAILABLE: "Service Unavailable.",
    HTTPStatus.INTERNAL_SERVER_ERROR: "Server Error.",
}


def answer_refusals_as_json_api(app: FastAPI) -> None:
    app.exception_handler(HTTPException)(_refuse_by_status)
    app.exception_handler(RequestValidationError)(_refuse_the_request)
    app.exception_handler(EmptyRecordingError)(_refuse_an_empty_recording)
    app.exception_handler(TranscriptionsUnavailableError)(
        _refuse_while_transcriptions_are_unavailable
    )
    app.exception_handler(TranscriptNotFoundError)(_refuse_a_transcript_out_of_reach)
    app.exception_handler(AccessTokenRefusedError)(_refuse_a_token_the_monolith_refuses)
    app.exception_handler(AccessUnknownError)(_refuse_while_the_access_is_unknown)
    app.exception_handler(TranscriptsUnavailableError)(_refuse_while_transcripts_are_unavailable)
    app.exception_handler(Exception)(_refuse_with_a_server_error)


# `ErrorDocument` as JSON Schema, written out: FastAPI would describe a response model
# under `application/json`, not under the media type the refusals are sent with.
_ERROR_DOCUMENT_SCHEMA = {
    "type": "object",
    "required": ["jsonapi", "errors"],
    "properties": {
        "jsonapi": {
            "type": "object",
            "required": ["version"],
            "properties": {"version": {"const": "1.1"}},
        },
        "errors": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["status", "detail"],
                "properties": {
                    "status": {"type": "string", "examples": ["422"]},
                    "detail": {"type": "string", "examples": ["This value should not be blank."]},
                    "source": {
                        "type": "object",
                        "properties": {
                            "pointer": {"type": "string", "examples": ["/tracks/0/key"]},
                            "header": {"type": "string", "examples": ["Content-Type"]},
                        },
                    },
                },
            },
        },
    },
}


def error_documents(*statuses: HTTPStatus) -> dict[int | str, dict[str, object]]:
    """The refusals of an endpoint, for its OpenAPI description."""
    return {
        status.value: {
            "description": status.phrase,
            "content": {JSON_API_MEDIA_TYPE: {"schema": _ERROR_DOCUMENT_SCHEMA}},
        }
        for status in statuses
    }


def _document(status: HTTPStatus, errors: Sequence[ErrorObject]) -> JSONResponse:
    document = ErrorDocument(jsonapi=JsonApiObject(version="1.1"), errors=list(errors))
    return JSONResponse(document, status_code=status, media_type=JSON_API_MEDIA_TYPE)


def _refusal(status: HTTPStatus) -> JSONResponse:
    detail = _DETAIL_OF_A_STATUS.get(status, f"{status.phrase}.")
    return _document(status, [ErrorObject(status=str(status.value), detail=detail)])


async def _refuse_by_status(_: Request, error: HTTPException) -> JSONResponse:
    status = HTTPStatus(error.status_code)
    response = _refusal(status)
    if error.headers:
        response.headers.update(error.headers)
    return response


async def _refuse_the_request(request: Request, error: RequestValidationError) -> JSONResponse:
    """A body not sent as JSON is `415`, one that is not a JSON object `400`, and each value
    of it that is refused a `422` that points at it."""
    refused = error.errors()
    of_the_body = any(value["loc"][0] == "body" for value in refused)
    if of_the_body and not _sent_as_json(request.headers.get("content-type", "")):
        status = HTTPStatus.UNSUPPORTED_MEDIA_TYPE
        return _document(
            status,
            [
                ErrorObject(
                    status=str(status.value),
                    detail="The request body must be sent as application/json.",
                    source=ErrorSource(header="Content-Type"),
                )
            ],
        )
    if any(
        value["type"] == "json_invalid" or tuple(value["loc"]) == ("body",) for value in refused
    ):
        return _refusal(HTTPStatus.BAD_REQUEST)
    status = HTTPStatus.UNPROCESSABLE_CONTENT
    return _document(
        status,
        [_refused_value(value["type"], value["input"], value["loc"]) for value in refused],
    )


async def _refuse_an_empty_recording(_: Request, _error: EmptyRecordingError) -> JSONResponse:
    status = HTTPStatus.UNPROCESSABLE_CONTENT
    return _document(
        status,
        [
            ErrorObject(
                status=str(status.value),
                detail="A recording names at least one track or one user whose track was lost.",
            )
        ],
    )


async def _refuse_while_transcriptions_are_unavailable(
    _: Request, error: TranscriptionsUnavailableError
) -> JSONResponse:
    logger.warning(
        "refused: PostgreSQL did not store the transcription",
        extra={
            "meeting_id": error.meeting_id,
            "duration_ms": round(error.waited_seconds * 1000, 3),
            "error": error.cause,
        },
    )
    return _refusal(HTTPStatus.SERVICE_UNAVAILABLE)


async def _refuse_a_transcript_out_of_reach(
    _: Request, _error: TranscriptNotFoundError
) -> JSONResponse:
    return _refusal(HTTPStatus.NOT_FOUND)


async def _refuse_a_token_the_monolith_refuses(
    _: Request, _error: AccessTokenRefusedError
) -> JSONResponse:
    return _refusal(HTTPStatus.UNAUTHORIZED)


async def _refuse_while_the_access_is_unknown(
    _: Request, error: AccessUnknownError
) -> JSONResponse:
    logger.warning(
        "refused: the monolith did not say what the member may do",
        extra={
            "workspace_id": error.workspace_id,
            "user_id": error.user_id,
            "duration_ms": round(error.waited_seconds * 1000, 3),
            "error": error.cause,
        },
    )
    return _refusal(HTTPStatus.SERVICE_UNAVAILABLE)


async def _refuse_while_transcripts_are_unavailable(
    _: Request, error: TranscriptsUnavailableError
) -> JSONResponse:
    logger.warning(
        "refused: PostgreSQL did not answer for the transcript",
        extra={
            "operation": error.operation,
            "meeting_id": error.meeting_id,
            "duration_ms": round(error.waited_seconds * 1000, 3),
            "error": error.cause,
        },
    )
    return _refusal(HTTPStatus.SERVICE_UNAVAILABLE)


async def _refuse_with_a_server_error(_: Request, _error: Exception) -> JSONResponse:
    return _refusal(HTTPStatus.INTERNAL_SERVER_ERROR)


def _sent_as_json(content_type: str) -> bool:
    """What FastAPI parses as JSON: `application/json` or a `+json` type, with parameters."""
    media_type = content_type.partition(";")[0].strip().lower()
    maintype, _, subtype = media_type.partition("/")
    return maintype == "application" and (subtype == "json" or subtype.endswith("+json"))


def _detail_of(kind: str, refused_value: object) -> str:
    if refused_value is None:
        return _DETAIL_OF_A_REFUSED_VALUE["blank"]
    return _DETAIL_OF_A_REFUSED_VALUE.get(kind, _DETAIL_OF_ANY_OTHER_REFUSED_VALUE)


def _refused_value(kind: str, refused_value: object, location: Sequence[object]) -> ErrorObject:
    """A refused value of the body is pointed at: `("body", "tracks", 0, "key")` becomes
    `/tracks/0/key`."""
    status = str(HTTPStatus.UNPROCESSABLE_CONTENT.value)
    detail = _detail_of(kind, refused_value)
    if location[0] != "body":
        return ErrorObject(status=status, detail=detail)
    pointer = "".join(f"/{step}" for step in location[1:])
    return ErrorObject(status=status, detail=detail, source=ErrorSource(pointer=pointer))
