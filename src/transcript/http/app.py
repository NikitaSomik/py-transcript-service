import asyncio
import logging
from collections.abc import Sequence
from http import HTTPStatus

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest

from transcript.http.request_log import RequestLogMiddleware
from transcript.readiness import Dependency, DependencyUnavailableError

logger = logging.getLogger(__name__)


def create_app(
    *, dependencies: Sequence[Dependency], registry: CollectorRegistry, ready_within: float
) -> FastAPI:
    app = FastAPI(title="Transcript", docs_url=None, redoc_url=None)
    requests = Counter(
        "transcript_http_requests",
        "HTTP requests answered, by route and status",
        ["method", "route", "status"],
        registry=registry,
    )
    app.add_middleware(RequestLogMiddleware, requests=requests)

    @app.get("/health")
    async def health() -> Response:
        return Response(status_code=HTTPStatus.OK)

    @app.get("/ready")
    async def ready() -> Response:
        answers = await asyncio.gather(
            *(_answers(dependency, within=ready_within) for dependency in dependencies)
        )
        if all(answers):
            return Response(status_code=HTTPStatus.OK)
        return Response(status_code=HTTPStatus.SERVICE_UNAVAILABLE)

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    return app


async def _answers(dependency: Dependency, *, within: float) -> bool:
    """Whether the dependency answers in time; logs why when it does not."""
    try:
        async with asyncio.timeout(within):
            await dependency.check()
    except DependencyUnavailableError as error:
        logger.warning(
            "not ready: %s does not answer: %s",
            dependency.name,
            error,
            extra={"dependency": dependency.name},
        )
        return False
    except TimeoutError:
        logger.warning(
            "not ready: %s does not answer within %ss",
            dependency.name,
            within,
            extra={"dependency": dependency.name},
        )
        return False
    return True
