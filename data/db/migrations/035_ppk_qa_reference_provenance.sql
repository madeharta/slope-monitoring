-- MAGRIS Milestone P2 / QA-only. REVIEW ONLY: do not auto-run.
-- Apply ONLY to isolated QA writer DB after verifying migration history.
-- Existing rows remain NULL; no invented provenance/backfill.
-- Cross-DB reference IDs cannot be foreign keys to the source/reference DB.
BEGIN;
ALTER TABLE public.ppk_qa_experimental_solutions
  ADD COLUMN IF NOT EXISTS base_reference_version_id BIGINT,
  ADD COLUMN IF NOT EXISTS input_fingerprint TEXT;
DO $check$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='ppk_qa_reference_version_positive' AND conrelid='public.ppk_qa_experimental_solutions'::regclass) THEN
    ALTER TABLE public.ppk_qa_experimental_solutions ADD CONSTRAINT ppk_qa_reference_version_positive CHECK (base_reference_version_id IS NULL OR base_reference_version_id > 0);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='ppk_qa_fingerprint_sha256' AND conrelid='public.ppk_qa_experimental_solutions'::regclass) THEN
    ALTER TABLE public.ppk_qa_experimental_solutions ADD CONSTRAINT ppk_qa_fingerprint_sha256 CHECK (input_fingerprint IS NULL OR input_fingerprint ~ '^[0-9a-f]{64}$');
  END IF;
END $check$;
COMMENT ON COLUMN public.ppk_qa_experimental_solutions.base_reference_version_id IS
 'Pinned VALIDATED uploaded BASE reference version ID when available; NULL on legacy rows. QA-only.';
COMMENT ON COLUMN public.ppk_qa_experimental_solutions.input_fingerprint IS
 'Deterministic input fingerprint matching ppk_qa_jobs; NOT the numeric job ID.';
COMMIT;
