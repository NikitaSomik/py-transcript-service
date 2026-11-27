from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from transcript.domain.recording import UserId


class Permission(StrEnum):
    VIEW = "view"


@dataclass(frozen=True, kw_only=True)
class MemberAccess:
    """The monolith's answer about one user in one workspace. Someone who is not a member,
    or a workspace that does not exist, has no permissions."""

    permissions: frozenset[str]

    def allows(self, permission: Permission) -> bool:
        return permission in self.permissions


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
    async def of_member(self, workspace_id: UUID, user_id: UserId) -> MemberAccess:
        """What the user may do in the workspace; raise `AccessUnknownError` when the
        monolith does not say."""
        ...
