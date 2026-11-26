import psycopg
from psycopg import AsyncConnection
from psycopg.rows import TupleRow
from psycopg_pool import AsyncConnectionPool

from transcript.readiness import DependencyUnavailableError

type Pool = AsyncConnectionPool[AsyncConnection[TupleRow]]

CONNECT_WITHIN_SECONDS = 2


def new_pool(database_url: str) -> Pool:
    """A pool that connects in the background once opened, so the API starts while the
    database is down and `/ready` reports it."""
    return AsyncConnectionPool(
        database_url,
        open=False,
        min_size=1,
        max_size=10,
        check=AsyncConnectionPool.check_connection,
        kwargs={"connect_timeout": CONNECT_WITHIN_SECONDS},
    )


class PostgreSQL:
    name = "postgresql"

    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    async def check(self) -> None:
        try:
            async with self._pool.connection() as connection:
                await connection.execute("SELECT 1")
        except psycopg.Error as error:
            raise DependencyUnavailableError(str(error)) from error
