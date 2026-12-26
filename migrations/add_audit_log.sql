-- QuickScribe Medical: append-only patient-data diary.
-- Apply in Supabase Dashboard -> SQL Editor.
-- Stores doctor id, patient id, action, result, time, and IP.
-- Does not store patient names or clinical text.

CREATE TABLE IF NOT EXISTS public.audit_log (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  doctor_id uuid NOT NULL,
  patient_id text NOT NULL DEFAULT '',
  job_id text NOT NULL DEFAULT '',
  action text NOT NULL CHECK (action IN ('open', 'create', 'upload', 'export', 'delete')),
  result text NOT NULL CHECK (result IN ('approved', 'denied')),
  ip text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE public.audit_log IS
  'Append-only diary of medical patient-data open, create, upload, export, and delete. No names or clinical content.';

CREATE INDEX IF NOT EXISTS idx_audit_log_doctor_created
  ON public.audit_log (doctor_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_audit_log_patient_created
  ON public.audit_log (patient_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_audit_log_created
  ON public.audit_log (created_at DESC);

ALTER TABLE public.audit_log ENABLE ROW LEVEL SECURITY;

-- Browser roles cannot read or write. Flask inserts with the service role.
REVOKE ALL ON TABLE public.audit_log FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON TABLE public.audit_log TO service_role;

CREATE OR REPLACE FUNCTION public.audit_log_append_only()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only';
END;
$$;

DROP TRIGGER IF EXISTS audit_log_no_update ON public.audit_log;
CREATE TRIGGER audit_log_no_update
BEFORE UPDATE OR DELETE ON public.audit_log
FOR EACH ROW
EXECUTE FUNCTION public.audit_log_append_only();

NOTIFY pgrst, 'reload schema';
