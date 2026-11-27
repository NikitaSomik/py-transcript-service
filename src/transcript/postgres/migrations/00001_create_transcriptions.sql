CREATE TABLE transcriptions (
    id uuid PRIMARY KEY,
    meeting_id uuid NOT NULL,
    workspace_id uuid NOT NULL,
    language text CHECK (language IN ('en', 'de', 'uk')),
    status text NOT NULL CHECK (status IN ('queued', 'failed')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX transcriptions_one_per_meeting ON transcriptions (meeting_id);

CREATE TABLE transcription_tracks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transcription_id uuid NOT NULL REFERENCES transcriptions (id) ON DELETE CASCADE,
    user_id bigint NOT NULL CHECK (user_id > 0),
    key text NOT NULL CHECK (key <> ''),
    started_at timestamptz NOT NULL
);

CREATE INDEX transcription_tracks_of_a_transcription ON transcription_tracks (transcription_id);

CREATE TABLE transcription_lost_users (
    transcription_id uuid NOT NULL REFERENCES transcriptions (id) ON DELETE CASCADE,
    user_id bigint NOT NULL CHECK (user_id > 0),
    PRIMARY KEY (transcription_id, user_id)
);
