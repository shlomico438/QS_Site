-- QuickScribe Medical: server-side TOTP step-up state.
-- Apply in Supabase Dashboard -> SQL Editor.

CREATE TABLE IF NOT EXISTS public.medical_mfa_state (
  user_id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
  mfa_verified_at timestamptz,
  fail_count integer NOT NULL DEFAULT 0 CHECK (fail_count >= 0),
  locked_until timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE public.medical_mfa_state IS
  'Per-doctor TOTP unlock time, consecutive failure count, and lockout for stored patient-data access.';

ALTER TABLE public.medical_mfa_state ENABLE ROW LEVEL SECURITY;
