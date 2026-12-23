import asyncio
import contextlib
import functools
import logging
import os
import secrets
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import timedelta

import httpx
import uvicorn

from transcript.accesscache.cache import AccessCache, ticks_every
from transcript.accesssignals.consumer import AccessSignals
from transcript.accesssignals.rabbitmq import RabbitMQSignalQueue
from transcript.accesstoken.verifier import AccessTokenVerifier
from transcript.config import (
    ApiConfig,
    ConfigurationError,
    WorkerConfig,
    api_config,
    database_url,
    worker_config,
)
from transcript.domain.delete_audio import DeleteAudio
from transcript.domain.read_transcript import ReadTranscript
from transcript.domain.take_recording import TakeRecording
from transcript.domain.transcribe_recording import TranscribeRecording
from transcript.http.app import create_app
from transcript.http.recordings import recordings_router
from transcript.http.transcripts import transcripts_router
from transcript.logs import json_log_handler
from transcript.metrics import new_registry
from transcript.monolith.access import MonolithAccess
from transcript.postgres.database import PostgreSQL, new_pool
from transcript.postgres.migrate import apply_migrations, packaged_migrations
from transcript.postgres.transcription_queue import PostgreSQLTranscriptionQueue
from transcript.postgres.transcriptions import PostgreSQLTranscriptions
from transcript.postgres.transcripts import PostgreSQLTranscripts
from transcript.s3.audio_store import S3AudioStore, new_s3_client
from transcript.s3.endpoint import S3Endpoint
from transcript.whisper.recognizer import WhisperSpeechRecognizer
from transcript.worker import (
    Pace,
    SystemClock,
    Worker,
    WorkerMetrics,
    WorkerUseCases,
    run_until_signalled,
    run_worker,
)

logger = logging.getLogger(__name__)

# Whoever asks for /ready has a timeout of its own: a dependency that accepts and then says
# nothing must not hold the answer past it.
READY_WITHIN_SECONDS = 2.0
S3_ANSWERS_WITHIN_SECONDS = 2.0
# A hand-over that PostgreSQL holds longer is answered 503; Meet hands it over again later.
POSTGRESQL_ANSWERS_WITHIN_SECONDS = 2.0
# A reader waits on the monolith; past this the read is answered 503, never guessed.
MONOLITH_ANSWERS_WITHIN_SECONDS = 2.0
SWEEP_EXPIRED_ACCESS_EVERY_SECONDS = 60
RABBITMQ_ANSWERS_WITHIN_SECONDS = 5.0

# A worker gives PostgreSQL longer than a hand-over gets: a save given up on throws away the
# attempt's recognition, and nobody waits on the worker's answer.
WORKER_POSTGRESQL_ANSWERS_WITHIN_SECONDS = 10.0

# A worker with nothing queued looks again this often; a hand-over waits at most this long
# before a worker claims it.
WORKER_LOOKS_AGAIN_AFTER = timedelta(seconds=5)

COMMANDS = "api, worker or migrate"


class UnknownCommandError(Exception):
    pass


def main() -> None:
    root = logging.getLogger()
    root.addHandler(json_log_handler(sys.stdout))
    root.setLevel(logging.INFO)
    try:
        run(sys.argv[1:], os.environ)
    except (ConfigurationError, UnknownCommandError) as refused:
        sys.stderr.write(f"transcript: {refused}\n")
        raise SystemExit(1) from refused


def run(command: Sequence[str], environ: Mapping[str, str]) -> None:
    """Serve the API, run the worker or apply the migrations, as `command` says."""
    match command:
        case ["api"]:
            asyncio.run(_serve_api(api_config(environ)))
        case ["worker"]:
            asyncio.run(run_until_signalled(functools.partial(_run_worker, worker_config(environ))))
        case ["migrate"]:
            applied = apply_migrations(database_url(environ), packaged_migrations())
            logger.info("the database is at the newest migration", extra={"applied": applied})
        case _:
            raise UnknownCommandError(f"transcript takes one command: {COMMANDS}")


async def _serve_api(config: ApiConfig) -> None:
    async with (
        new_pool(config.database_url) as pool,
        httpx.AsyncClient(timeout=S3_ANSWERS_WITHIN_SECONDS, trust_env=False) as s3_client,
        httpx.AsyncClient(trust_env=False) as monolith_client,
    ):
        registry = new_registry()
        access = AccessCache(
            MonolithAccess(
                config.monolith_url,
                service_token=config.transcript_service_token,
                answers_within=MONOLITH_ANSWERS_WITHIN_SECONDS,
                client=monolith_client,
            ),
            wall_clock=SystemClock().now,
            monotonic_clock=time.monotonic,
            registry=registry,
        )
        signals = AccessSignals(
            RabbitMQSignalQueue(
                config.rabbitmq_url,
                exchange=config.access_signals_exchange,
                answers_within=RABBITMQ_ANSWERS_WITHIN_SECONDS,
            ),
            access=access,
            random=secrets.SystemRandom(),
            wait=asyncio.sleep,
            registry=registry,
        )
        app = create_app(
            dependencies=[PostgreSQL(pool), S3Endpoint(config.s3_url, s3_client)],
            registry=registry,
            ready_within=READY_WITHIN_SECONDS,
            routers=[
                recordings_router(
                    take_recording=TakeRecording(
                        PostgreSQLTranscriptions(
                            pool, answers_within=POSTGRESQL_ANSWERS_WITHIN_SECONDS
                        )
                    ),
                    recordings_token=config.recordings_token,
                ),
                transcripts_router(
                    read_transcript=ReadTranscript(
                        transcripts=PostgreSQLTranscripts(
                            pool, answers_within=POSTGRESQL_ANSWERS_WITHIN_SECONDS
                        ),
                        access=access,
                    ),
                    access_tokens=AccessTokenVerifier(config.access_token_public_key),
                ),
            ],
            running_beside=[
                access.running(ticks_every(SWEEP_EXPIRED_ACCESS_EVERY_SECONDS)),
                signals.running(),
            ],
        )
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=config.listen.host,
                port=config.listen.port,
                log_config=None,
                access_log=False,
                server_header=False,
            )
        )
        await server.serve()


async def _run_worker(config: WorkerConfig, stop: asyncio.Event) -> None:
    logger.info(
        "the worker loads its model",
        extra={"model": config.whisper_model, "revision": config.whisper_model_revision},
    )
    recognizer = await asyncio.to_thread(
        WhisperSpeechRecognizer.loaded,
        config.whisper_model,
        revision=config.whisper_model_revision,
        models_dir=config.whisper_models_dir,
    )
    if stop.is_set():
        return
    clock = SystemClock()
    registry = new_registry()
    s3_client = new_s3_client(
        config.s3_url,
        region=config.s3_region,
        credentials=config.s3_credentials,
        answers_within=S3_ANSWERS_WITHIN_SECONDS,
    )
    with contextlib.closing(s3_client):
        async with new_pool(config.database_url) as pool:
            transcriptions = PostgreSQLTranscriptionQueue(
                pool, answers_within=WORKER_POSTGRESQL_ANSWERS_WITHIN_SECONDS
            )
            audio_store = S3AudioStore(s3_client, bucket=config.s3_bucket)
            worker = Worker(
                transcriptions=transcriptions,
                use_cases=WorkerUseCases(
                    transcribe=TranscribeRecording(
                        transcriptions=transcriptions,
                        audio_store=audio_store,
                        recognizer=recognizer,
                        clock=clock,
                    ),
                    delete_audio=DeleteAudio(
                        transcriptions=transcriptions, audio_store=audio_store
                    ),
                ),
                clock=clock,
                pace=Pace(
                    lease=config.lease,
                    renew_every=config.lease_renewed_every,
                    idle=WORKER_LOOKS_AGAIN_AFTER,
                ),
                metrics=WorkerMetrics(registry),
            )
            await run_worker(
                worker, metrics_listen=config.metrics_listen, registry=registry, stop=stop
            )
