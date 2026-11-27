"""The API's OpenAPI document, written to `docs/openapi.json` by
`uv run python -m tests.openapi`; `test_openapi.py` fails while the file is stale."""

import json
import secrets
from pathlib import Path

from transcript.domain.take_recording import TakeRecording
from transcript.http.app import create_app
from transcript.metrics import new_registry
from transcript.postgres.database import new_pool
from transcript.postgres.transcriptions import PostgreSQLTranscriptions

DOCUMENT = Path(__file__).parent.parent / "docs" / "openapi.json"


def openapi_document() -> str:
    """The document of an app that is never served, so its dependencies are never asked."""
    never_opened = new_pool("postgresql://describing-the-api-only")
    app = create_app(
        dependencies=[],
        registry=new_registry(),
        ready_within=1.0,
        take_recording=TakeRecording(PostgreSQLTranscriptions(never_opened, answers_within=1.0)),
        recordings_token=secrets.token_urlsafe(32),
    )
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    DOCUMENT.write_text(openapi_document())
