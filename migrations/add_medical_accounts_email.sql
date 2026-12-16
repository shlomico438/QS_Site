-- Store the doctor's login email on medical_accounts for ops and invoicing.
-- Apply in Supabase Dashboard -> SQL Editor, then run:
--   python scripts/backfill_medical_account_emails.py

ALTER TABLE public.medical_accounts
  ADD COLUMN IF NOT EXISTS email text;

CREATE INDEX IF NOT EXISTS idx_medical_accounts_email
  ON public.medical_accounts (lower(email));

COMMENT ON COLUMN public.medical_accounts.email IS
  'Doctor login email copied from Auth. Used for invoices, billing mail, and ops lookup.';
