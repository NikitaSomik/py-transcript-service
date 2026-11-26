import logging
import re
import time
import uuid

from prometheus_client import Counter
from starlette.datastructures import Headers, MutableHeaders
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from transcript.logs import REQUEST_ID

logger = logging.getLogger(__name__)

# What a client may send as its request's id: enough for a UUID or nginx' $request_id, and
# nothing that would break a log line or let a client fill the logs.
_FIT_FOR_A_LOG = re.compile(r"[A-Za-z0-9._:-]{1,128}")

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


class RequestTelemetryMiddleware:
    """Gives every request an id, returns it in `X-Request-Id`, logs one line when the
    request is answered and counts it by route and status."""

    def __init__(self, app: ASGIApp, *, requests: Counter) -> None:
        self._app = app
        self._requests = requests

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        request_id = _request_id(Headers(scope=scope).get("x-request-id"))
        status = 500

        async def send_with_the_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-Id"] = request_id
            await send(message)

        bound = REQUEST_ID.set(request_id)
        started = time.perf_counter()
        try:
            await self._app(scope, receive, send_with_the_id)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            method = scope["method"] if scope["method"] in _METHODS else "other"
            self._requests.labels(method=method, route=_route(scope), status=str(status)).inc()
            logger.info(
                "request",
                extra={
                    "method": method,
                    "path": scope["path"],
                    "status": status,
                    "duration_ms": duration_ms,
                },
            )
            REQUEST_ID.reset(bound)


def _request_id(sent: str | None) -> str:
    if sent is not None and _FIT_FOR_A_LOG.fullmatch(sent):
        return sent
    return uuid.uuid4().hex


def _route(scope: Scope) -> str:
    """The route's template, so that the paths a client makes up do not each become a
    series of their own."""
    route = scope.get("route")
    if isinstance(route, Route):
        return route.path
    return "unmatched"
