import io
import json
import logging

from transcript.logs import REQUEST_ID, json_log_handler


def test_a_line_carries_the_extras_and_not_uvicorns_coloured_copy() -> None:
    stream = io.StringIO()
    log = logging.getLogger("test_logs.extras")
    log.addHandler(json_log_handler(stream))
    log.propagate = False

    log.warning("Started %s", "Müller", extra={"port": 8080, "color_message": "\x1b[36m"})

    line = json.loads(stream.getvalue())
    assert line["message"] == "Started Müller"
    assert line["level"] == "WARNING"
    assert line["logger"] == "test_logs.extras"
    assert line["port"] == 8080
    assert "color_message" not in line
    assert "request_id" not in line


def refuse() -> None:
    raise ValueError("refused")


def test_a_line_carries_the_exception_and_the_request_being_handled() -> None:
    stream = io.StringIO()
    log = logging.getLogger("test_logs.exception")
    log.addHandler(json_log_handler(stream))
    log.propagate = False
    bound = REQUEST_ID.set("request-1")

    try:
        refuse()
    except ValueError:
        log.exception("failed")
    finally:
        REQUEST_ID.reset(bound)

    line = json.loads(stream.getvalue())
    assert line["request_id"] == "request-1"
    assert "ValueError: refused" in str(line["exception"])
