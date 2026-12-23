ALTER TABLE transcription_tracks
    ADD COLUMN audio_gone boolean NOT NULL DEFAULT false;

CREATE INDEX transcription_tracks_with_audio ON transcription_tracks (id)
    WHERE NOT audio_gone;
