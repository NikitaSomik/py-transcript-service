import pytest

from transcript.accesssignals.rabbitmq import type_name_in


@pytest.mark.parametrize(
    ("headers", "type_name"),
    [
        # pamqp decodes a long string to `str`, and to `bytes` when it is no UTF-8
        # (`pamqp.decode.long_str`), as RabbitMQ delivered Symfony's header in a check by hand.
        pytest.param({"type": "auth.logged_out"}, "auth.logged_out", id="a text"),
        pytest.param({"type": b"\xff\xfe"}, None, id="bytes that are no utf-8"),
        pytest.param({}, None, id="no type header"),
        pytest.param({"type": 5}, None, id="a number"),
    ],
)
def test_the_type_name_is_read_from_the_type_header(
    headers: dict[str, object], type_name: str | None
) -> None:
    assert type_name_in(headers) == type_name
