import asyncio
import logging
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from http import HTTPStatus

from fastapi import APIRouter, FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest

from transcript.http.jsonapi import answer_refusals_as_json_api
from transcript.http.request_body_limit import RequestBodyLimitMiddleware
from transcript.http.request_telemetry import RequestTelemetryMiddleware
from transcript.readiness import Dependency, DependencyUnavailableError

logger = logging.getLogger(__name__)

REQUEST_BODY_AT_MOST = 1024 * 1024


def create_app(
    *,
    dependencies: Sequence[Dependency],
    registry: CollectorRegistry,
    ready_within: float,
    routers: Sequence[APIRouter],
    running_beside: Sequence[AbstractAsyncContextManager[None]],
) -> FastAPI:
    """The API, which runs the work given in `running_beside` while it serves: each is
    entered in order when it starts, and left in reverse when it stops."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as running:
            for work in running_beside:
                await running.enter_async_context(work)
            yield

    app = FastAPI(title="Transcript", docs_url=None, redoc_url=None, lifespan=lifespan)
    requests = Counter(
        "transcript_http_requests",
        "HTTP requests answered, by route and status",
        ["method", "route", "status"],
        registry=registry,
    )
    app.add_middleware(RequestBodyLimitMiddleware, at_most=REQUEST_BODY_AT_MOST)
    app.add_middleware(RequestTelemetryMiddleware, requests=requests)
    answer_refusals_as_json_api(app)

    @app.get("/health")
    async def health() -> Response:
        return Response(status_code=HTTPStatus.OK)

    @app.get("/ready")
    async def ready() -> Response:
        answers = await asyncio.gather(
            *(
                _answers_in_time_or_logs_why_not(dependency, within=ready_within)
                for dependency in dependencies
            )
        )
        if all(answers):
            return Response(status_code=HTTPStatus.OK)
        return Response(status_code=HTTPStatus.SERVICE_UNAVAILABLE)

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    for router in routers:
        app.include_router(router)
    return app


async def _answers_in_time_or_logs_why_not(dependency: Dependency, *, within: float) -> bool:
    started = time.perf_counter()
    try:
        async with asyncio.timeout(within):
            await dependency.check()
    except DependencyUnavailableError as error:
        reason = str(error)
    except TimeoutError:
        reason = f"no answer within {within}s"
    else:
        return True
    logger.warning(
        "not ready: %s does not answer",
        dependency.name,
        extra={
            "dependency": dependency.name,
            "error": reason,
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
        },
    )
    return False
