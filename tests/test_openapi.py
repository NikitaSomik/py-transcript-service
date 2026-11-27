import json

from tests.openapi import DOCUMENT, openapi_document


def test_the_openapi_document_describes_the_api_as_it_is() -> None:
    assert json.loads(DOCUMENT.read_text()) == json.loads(openapi_document()), (
        "docs/openapi.json is stale: run `uv run python -m tests.openapi`"
    )
