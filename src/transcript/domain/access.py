from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import NewType, Protocol, override
from uuid import UUID

from transcript.domain.recording import UserId

TokenId = NewType("TokenId", str)
"""An access token's id, its `jti` claim, by which a logout names it."""


class Permission(StrEnum):
    VIEW = "view"


@dataclass(frozen=True, kw_only=True)
class MemberAccess:
    """The monolith's answer about one user in one workspace. Someone who is not a member,
    or a workspace that does not exist, has no permissions."""

    permissions: frozenset[str]

    def allows(self, permission: Permission) -> bool:
        return permission in self.permissions


@dataclass(frozen=True, kw_only=True)
class AccessToken:
    """A member's access token that Transcript has verified: the token as the browser sent
    it, which the monolith is asked with, its id, which a logout names, the user it names
    and when it expires."""

    raw: str = field(repr=False)
    jti: TokenId = field(repr=False)
    user_id: UserId
    expires_at: datetime

    @override
    def __str__(self) -> str:
        """The token's user and not the token, so that a token printed or logged by mistake
        does not land where anyone who reads it could use it."""
        return f"the access token of user {self.user_id}"


class AccessTokenRefusedError(Exception):
    """The monolith refused the member's access token although Transcript verified it: the
    member logged out, or the token is not one the monolith takes."""

    def __init__(self, *, workspace_id: UUID, user_id: UserId) -> None:
        super().__init__(
            f"the monolith refused the access token of user {user_id} in workspace {workspace_id}"
        )


class AccessUnknownError(Exception):
    """The monolith did not say what the member may do: it was down, slow, or answered what
    Transcript cannot read. Transcript then refuses; it never guesses a permission."""

    def __init__(
        self, *, workspace_id: UUID, user_id: UserId, waited_seconds: float, cause: str
    ) -> None:
        super().__init__(
            f"ask the monolith for the meeting access of user {user_id} in workspace "
            f"{workspace_id}, after {waited_seconds:.3f}s: {cause}"
        )
        self.workspace_id = workspace_id
        self.user_id = user_id
        self.waited_seconds = waited_seconds
        self.cause = cause


class Access(Protocol):
    async def of_member(self, workspace_id: UUID, token: AccessToken) -> MemberAccess:
        """What the member the token names may do in the workspace; raise
        `AccessTokenRefusedError` when the monolith refuses the token, and
        `AccessUnknownError` when it does not say."""
        ...
