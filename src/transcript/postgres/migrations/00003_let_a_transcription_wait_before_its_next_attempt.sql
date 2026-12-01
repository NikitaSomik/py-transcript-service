ALTER TABLE transcriptions
    ADD COLUMN next_attempt_due_at timestamptz,
    ADD CONSTRAINT transcriptions_waiting_only_while_queued
        CHECK (next_attempt_due_at IS NULL OR status = 'queued');
