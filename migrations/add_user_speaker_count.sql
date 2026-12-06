-- One number per regular user: last speaker-identification choice.
-- 0 = they started a transcription with speaker identification off.
-- 1–5 = how many speakers they asked for. "5+" is stored as 5.
-- Apply in the Supabase SQL editor. Existing rows stay 0 until the next regular transcription.

alter table public.user_credits
    add column if not exists speaker_count smallint not null default 0;

alter table public.user_credits
    drop constraint if exists user_credits_speaker_count_range;

alter table public.user_credits
    add constraint user_credits_speaker_count_range
    check (speaker_count >= 0 and speaker_count <= 5);
