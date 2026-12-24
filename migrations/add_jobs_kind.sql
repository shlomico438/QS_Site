-- Distinguish visit recordings from later patient documents (lab results, etc.).
-- Apply in Supabase Dashboard → SQL Editor, then reload PostgREST schema:
--   NOTIFY pgrst, 'reload schema';

ALTER TABLE public.jobs
  ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'recording';

ALTER TABLE public.jobs
  DROP CONSTRAINT IF EXISTS jobs_kind_check;

ALTER TABLE public.jobs
  ADD CONSTRAINT jobs_kind_check
  CHECK (kind IN ('recording', 'document'));

COMMENT ON COLUMN public.jobs.kind IS
  'Patient-history item type: recording (visit audio/transcript) or document (uploaded file).';

CREATE INDEX IF NOT EXISTS jobs_user_kind_created_idx
  ON public.jobs (user_id, kind, created_at DESC);
