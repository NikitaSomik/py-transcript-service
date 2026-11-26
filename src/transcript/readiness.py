"""What `/ready` asks of each service Transcript depends on."""

from typing import Protocol


class DependencyUnavailableError(Exception):
    pass


class Dependency(Protocol):
    @property
    def name(self) -> str: ...

    async def check(self) -> None:
        """Return when the dependency answers; raise `DependencyUnavailableError` if not."""
        ...
