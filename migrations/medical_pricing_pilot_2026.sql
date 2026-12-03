-- Pilot is 7 days. Professional and Clinic have no hour cap.
-- Clinic is priced per doctor, from 3 doctors, so the old 5-seat cap is lifted.
-- Apply in Supabase Dashboard -> SQL Editor before selling a clinic of more than 5 doctors.

ALTER TABLE public.medical_accounts
  ALTER COLUMN trial_expires_at SET DEFAULT (now() + interval '7 days');

ALTER TABLE public.medical_accounts
  ADD COLUMN IF NOT EXISTS billing_interval text NOT NULL DEFAULT 'month';

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'medical_accounts_billing_interval_check'
  ) THEN
    ALTER TABLE public.medical_accounts
      ADD CONSTRAINT medical_accounts_billing_interval_check
      CHECK (billing_interval IN ('month', 'year'));
  END IF;
END $$;

DO $$
DECLARE
  r record;
BEGIN
  FOR r IN
    SELECT con.conname
    FROM pg_constraint con
    JOIN pg_class rel ON rel.oid = con.conrelid
    JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace
    WHERE nsp.nspname = 'public'
      AND rel.relname = 'medical_accounts'
      AND con.contype = 'c'
      AND pg_get_constraintdef(con.oid) ILIKE '%seat_limit%'
      AND con.conname <> 'medical_accounts_seat_limit_range'
  LOOP
    EXECUTE format('ALTER TABLE public.medical_accounts DROP CONSTRAINT %I', r.conname);
  END LOOP;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'medical_accounts_seat_limit_range'
  ) THEN
    ALTER TABLE public.medical_accounts
      ADD CONSTRAINT medical_accounts_seat_limit_range
      CHECK (seat_limit BETWEEN 1 AND 100);
  END IF;
END $$;

ALTER TABLE public.medical_subscription_payments
  ADD COLUMN IF NOT EXISTS billing_interval text NOT NULL DEFAULT 'month';

ALTER TABLE public.medical_subscription_payments
  ADD COLUMN IF NOT EXISTS seat_count integer NOT NULL DEFAULT 1;

COMMENT ON COLUMN public.medical_accounts.included_seconds IS
  'Included transcription seconds for the period. Professional and Clinic use 2000000000 (no hour cap). Starter and the 7-day pilot use 108000 (30 hours).';

CREATE OR REPLACE FUNCTION public.record_medical_usage(
  p_user_id uuid,
  p_runpod_job_id text,
  p_duration_seconds numeric
)
RETURNS public.medical_accounts
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  acct public.medical_accounts%ROWTYPE;
  next_usage bigint;
  next_overage bigint;
BEGIN
  IF p_duration_seconds IS NULL OR p_duration_seconds <= 0 THEN
    RAISE EXCEPTION 'duration_seconds must be positive';
  END IF;

  SELECT * INTO acct
  FROM public.medical_accounts
  WHERE user_id = p_user_id
  FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'medical account not found';
  END IF;

  IF EXISTS (
    SELECT 1 FROM public.medical_usage_events
    WHERE user_id = p_user_id AND runpod_job_id = p_runpod_job_id
  ) THEN
    RETURN acct;
  END IF;

  next_usage := acct.current_period_usage_seconds + CEIL(p_duration_seconds)::bigint;
  -- Professional and Clinic are not hour-capped.
  next_overage := CASE
    WHEN acct.subscription_plan IN ('professional', 'clinic') THEN 0
    ELSE GREATEST(0, next_usage - acct.included_seconds)
  END;

  INSERT INTO public.medical_usage_events (
    user_id,
    runpod_job_id,
    duration_seconds,
    billing_cycle_started_at,
    billing_cycle_ends_at,
    included_seconds_at_charge,
    overage_seconds_after_charge
  ) VALUES (
    p_user_id,
    p_runpod_job_id,
    p_duration_seconds,
    acct.billing_cycle_started_at,
    acct.billing_cycle_ends_at,
    acct.included_seconds,
    next_overage
  );

  UPDATE public.medical_accounts
  SET current_period_usage_seconds = next_usage,
      overage_seconds = next_overage,
      updated_at = now()
  WHERE user_id = p_user_id
  RETURNING * INTO acct;

  RETURN acct;
END;
$$;

CREATE OR REPLACE FUNCTION public.activate_medical_plan(
  p_user_id uuid,
  p_plan text,
  p_cycle_started_at timestamptz DEFAULT now(),
  p_interval text DEFAULT 'month',
  p_seats integer DEFAULT NULL
)
RETURNS public.medical_accounts
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  plan_seconds integer;
  plan_seats integer;
  cycle_end timestamptz;
  acct public.medical_accounts%ROWTYPE;
BEGIN
  plan_seconds := CASE p_plan
    WHEN 'starter' THEN 108000
    WHEN 'professional' THEN 2000000000
    WHEN 'clinic' THEN 2000000000
    ELSE NULL
  END;
  IF p_plan = 'clinic' THEN
    plan_seats := GREATEST(3, LEAST(COALESCE(p_seats, 3), 100));
  ELSE
    plan_seats := 1;
  END IF;
  IF plan_seconds IS NULL THEN
    RAISE EXCEPTION 'invalid medical plan';
  END IF;
  IF COALESCE(p_interval, 'month') = 'year' THEN
    cycle_end := p_cycle_started_at + interval '1 year';
  ELSE
    cycle_end := p_cycle_started_at + interval '1 month';
  END IF;

  UPDATE public.medical_accounts
  SET subscription_plan = p_plan,
      subscription_status = 'active',
      billing_interval = CASE WHEN p_interval = 'year' THEN 'year' ELSE 'month' END,
      billing_cycle_started_at = p_cycle_started_at,
      billing_cycle_ends_at = cycle_end,
      included_seconds = plan_seconds,
      current_period_usage_seconds = 0,
      overage_seconds = 0,
      seat_limit = plan_seats,
      updated_at = now()
  WHERE user_id = p_user_id
  RETURNING * INTO acct;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'medical account not found';
  END IF;
  RETURN acct;
END;
$$;
