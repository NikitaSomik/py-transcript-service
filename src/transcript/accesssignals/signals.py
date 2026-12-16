"""The monolith's signals to forget a member's access, as their bodies are parsed (monolith
0044, 0046). Only the fields Transcript reads are parsed: fields are only added."""

import json
import re
from dataclasses import dataclass
from uuid import UUID

from transcript.domain.access import TokenId
from transcript.domain.recording import HIGHEST_USER_ID, UserId

# The schema's pattern: a UUID in its canonical form only, as the monolith writes it.
_A_WORKSPACE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@dataclass(frozen=True, kw_only=True)
class MembershipEnded:
    """A member left the workspace or was removed from it."""

    workspace_id: UUID
    user_id: UserId


@dataclass(frozen=True, kw_only=True)
class MemberPermissionsChanged:
    """A member's role in the workspace changed; the signal never says to what."""

    workspace_id: UUID
    user_id: UserId


@dataclass(frozen=True, kw_only=True)
class LoggedOut:
    """The access token with this id was logged out."""

    jti: TokenId


type Signal = MembershipEnded | MemberPermissionsChanged | LoggedOut


class UnparsedSignalError(Exception):
    """A message that is none of the signals Transcript reads, or one whose body is not the
    monolith's."""


def parse_signal(type_name: str | None, body: bytes) -> Signal:
    """The signal a message of the given type carries, by its body."""
    match type_name:
        case "workspace.membership_ended":
            workspace_id, user_id = _member_in(_fields_of(body))
            return MembershipEnded(workspace_id=workspace_id, user_id=user_id)
        case "workspace.member_permissions_changed":
            workspace_id, user_id = _member_in(_fields_of(body))
            return MemberPermissionsChanged(workspace_id=workspace_id, user_id=user_id)
        case "auth.logged_out":
            jti = _fields_of(body).get("jti")
            if not isinstance(jti, str) or jti == "":
                raise UnparsedSignalError("its jti is not a token id")
            return LoggedOut(jti=TokenId(jti))
        case _:
            raise UnparsedSignalError("its type is none of the signals Transcript reads")


def _fields_of(body: bytes) -> dict[str, object]:
    try:
        fields: object = json.loads(body)
    # A body nested deeper than the parser's stack is not one the monolith sends either.
    except (ValueError, RecursionError) as malformed:
        raise UnparsedSignalError(
            f"its body is not JSON: {type(malformed).__name__}"
        ) from malformed
    if not isinstance(fields, dict):
        raise UnparsedSignalError("its body is not a JSON object")
    return fields


def _member_in(fields: dict[str, object]) -> tuple[UUID, UserId]:
    workspace_id = fields.get("workspace_id")
    if not isinstance(workspace_id, str) or not _A_WORKSPACE_ID.fullmatch(workspace_id):
        raise UnparsedSignalError("its workspace_id is not a workspace id")
    user_id = fields.get("user_id")
    # `bool` is an `int` in Python, and `true` no user id in JSON.
    if type(user_id) is not int or not 0 < user_id <= HIGHEST_USER_ID:
        raise UnparsedSignalError("its user_id is not a user id")
    return UUID(workspace_id), UserId(user_id)
