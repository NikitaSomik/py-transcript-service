ALTER TABLE transcriptions DROP CONSTRAINT transcriptions_finished_once_done;

-- A transcription failed before now has no record of when it failed: the time it was handed
-- over stands for it, exact for one failed at the hand-over, early for one the worker failed.
UPDATE transcriptions SET finished_at = created_at WHERE status = 'failed';

ALTER TABLE transcriptions
    ADD CONSTRAINT transcriptions_finished_once_final
        CHECK ((status IN ('done', 'failed')) = (finished_at IS NOT NULL));
