ALTER TABLE transcriptions DROP CONSTRAINT transcriptions_status_check;

ALTER TABLE transcriptions
    ADD CONSTRAINT transcriptions_status_check
        CHECK (status IN ('queued', 'processing', 'done', 'failed')),
    ADD COLUMN attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    ADD COLUMN claim_id uuid,
    ADD COLUMN lease_expires_at timestamptz,
    ADD COLUMN finished_at timestamptz,
    ADD COLUMN transcript_language text CHECK (transcript_language IN ('en', 'de', 'uk')),
    ADD COLUMN recognized_by_model text CHECK (recognized_by_model <> ''),
    ADD COLUMN recognized_by_revision text CHECK (recognized_by_revision <> ''),
    ADD COLUMN recognized_by_engine text CHECK (recognized_by_engine <> ''),
    ADD CONSTRAINT transcriptions_claimed_while_processing
        CHECK ((status = 'processing') = (claim_id IS NOT NULL AND lease_expires_at IS NOT NULL)),
    ADD CONSTRAINT transcriptions_finished_once_done
        CHECK ((status = 'done') = (finished_at IS NOT NULL)),
    ADD CONSTRAINT transcriptions_recognized_once_done
        CHECK (
            (status = 'done') = (recognized_by_model IS NOT NULL)
            AND (status = 'done') = (recognized_by_revision IS NOT NULL)
            AND (status = 'done') = (recognized_by_engine IS NOT NULL)
        );

CREATE INDEX transcriptions_oldest_queued ON transcriptions (created_at, id)
    WHERE status = 'queued';

CREATE INDEX transcriptions_processing_by_lease
    ON transcriptions (lease_expires_at) WHERE status = 'processing';

CREATE TABLE transcription_phrases (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transcription_id uuid NOT NULL REFERENCES transcriptions (id) ON DELETE CASCADE,
    user_id bigint NOT NULL CHECK (user_id > 0),
    started_at timestamptz NOT NULL,
    ended_at timestamptz NOT NULL CHECK (ended_at >= started_at),
    text text NOT NULL
);

CREATE INDEX transcription_phrases_of_a_transcription
    ON transcription_phrases (transcription_id, started_at);
