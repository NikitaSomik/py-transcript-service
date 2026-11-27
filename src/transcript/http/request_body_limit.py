from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestBodyLimitMiddleware:
    """Refuses a request body over `at_most` bytes with `413`, before reading it when its
    `Content-Length` says so. The refusal is raised to the app's exception handlers, so it
    is answered like every other one; Starlette's own limit answers it in plain text."""

    def __init__(self, app: ASGIApp, *, at_most: int) -> None:
        self._app = app
        self._at_most = at_most

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length", "")
        received = 0

        async def receive_at_most() -> Message:
            nonlocal received
            if declared.isdigit() and int(declared) > self._at_most:
                raise HTTPException(413)
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._at_most:
                    raise HTTPException(413)
            return message

        await self._app(scope, receive_at_most, send)
