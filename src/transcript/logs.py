"""JSON log lines on standard output, each with the request's id when there is one."""

import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TextIO, override

REQUEST_ID: ContextVar[str | None] = ContextVar("request_id", default=None)

# uvicorn adds `color_message`, the message again with terminal colours, for its own console.
_NOT_EXTRAS = frozenset(
    {*logging.makeLogRecord({}).__dict__, "message", "asctime", "taskName", "color_message"}
)


def json_log_handler(stream: TextIO) -> logging.Handler:
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JSONFormatter())
    handler.addFilter(RequestIdFilter())
    return handler


class JSONFormatter(logging.Formatter):
    """One JSON object per line: time, level, logger, message and the record's extras."""

    @override
    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        line.update(
            (key, value) for key, value in record.__dict__.items() if key not in _NOT_EXTRAS
        )
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str, ensure_ascii=False)


class RequestIdFilter(logging.Filter):
    """Adds the id of the request being handled to every record logged while it is."""

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        request_id = REQUEST_ID.get()
        if request_id is not None and "request_id" not in record.__dict__:
            record.__dict__["request_id"] = request_id
        return True
