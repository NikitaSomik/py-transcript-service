"""The API's OpenAPI document, written to `docs/openapi.json` by
`uv run python -m tests.openapi`; `test_openapi.py` fails while the file is stale."""

import asyncio
import json
import secrets
from pathlib import Path

import httpx

from tests.running import UNREACHABLE_MONOLITH, monoliths_signing_key
from transcript.accesstoken.verifier import AccessTokenVerifier
from transcript.domain.read_transcript import ReadTranscript
from transcript.domain.take_recording import TakeRecording
from transcript.http.app import create_app
from transcript.http.recordings import recordings_router
from transcript.http.transcripts import transcripts_router
from transcript.metrics import new_registry
from transcript.monolith.access import MonolithAccess
from transcript.postgres.database import new_pool
from transcript.postgres.transcriptions import PostgreSQLTranscriptions
from transcript.postgres.transcripts import PostgreSQLTranscripts

DOCUMENT = Path(__file__).parent.parent / "docs" / "openapi.json"


def openapi_document() -> str:
    """The document of an app that is never served, so its dependencies are never asked."""
    never_opened = new_pool("postgresql://describing-the-api-only")
    never_used = httpx.AsyncClient(trust_env=False)
    app = create_app(
        dependencies=[],
        registry=new_registry(),
        ready_within=1.0,
        routers=[
            recordings_router(
                take_recording=TakeRecording(
                    PostgreSQLTranscriptions(never_opened, answers_within=1.0)
                ),
                recordings_token=secrets.token_urlsafe(32),
            ),
            transcripts_router(
                read_transcript=ReadTranscript(
                    transcripts=PostgreSQLTranscripts(never_opened, answers_within=1.0),
                    access=MonolithAccess(
                        UNREACHABLE_MONOLITH,
                        service_token=secrets.token_urlsafe(32),
                        answers_within=1.0,
                        client=never_used,
                    ),
                ),
                access_tokens=AccessTokenVerifier(monoliths_signing_key().public_key()),
            ),
        ],
        running_beside=[],
    )
    document = json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"
    asyncio.run(never_used.aclose())
    return document


if __name__ == "__main__":
    DOCUMENT.write_text(openapi_document())
