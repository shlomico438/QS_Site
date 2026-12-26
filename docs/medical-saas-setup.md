# QuickScribe Medical SaaS setup

## 1. Database

Run `migrations/add_medical_saas_accounts.sql` in the Supabase SQL Editor.

Apply `migrations/add_medical_accounts_email.sql` so each doctor account stores the login email. Then backfill existing rows with `python scripts/backfill_medical_account_emails.py`.

The migration creates:

- Medical professional profiles and trial/subscription state
- Current billing-period counters
- An idempotent transcription usage ledger
- Service-role-only Cardcom token storage
- Subscription payment records
- Atomic usage and plan-activation SQL functions

## 2. Cardcom

The Cardcom terminal must be enabled by Cardcom/Shva for:

- `ChargeAndCreateToken` through Low Profile
- Token charging through `Transactions/Transaction`
- Recurring/direct-debit transactions (`IsAutoRecurringPayment`)

Use the existing Cardcom variables:

- `CARDCOM_ENABLED=true`
- `CARDCOM_TERMINAL_NUMBER`
- `CARDCOM_API_NAME`
- `CARDCOM_API_PASSWORD`
- `CARDCOM_SANDBOX=true` while testing Cardcom's hosted sandbox

Internal `SIMULATION_MODE` activates a medical plan without contacting Cardcom.

## 3. Monthly renewals and overage

Set a long random value:

```text
MEDICAL_BILLING_CRON_SECRET=<random-secret>
```

The shared EventBridge Lambda (`scripts/setup_cardcom_renewal_schedule.py`) posts this endpoint daily at 12:45 Asia/Jerusalem after Unlimited renewals. The same run then dumps the Supabase database to `s3://quickscribe-db-backup/supabase/` and keeps dumps for 30 days. Redeploy the Lambda after pulling so medical and the backup are included:

```text
set AWS_PROFILE=quickscribe-ecs
python scripts/setup_cardcom_renewal_schedule.py --apply
```

The dump uses `pg_dump` and needs `SUPABASE_DB_URL` in the shared `quickscribe-environment` secret. Use the **Session pooler** URI from Supabase (port 5432), not the IPv6-only direct host. The value is never printed.

Manual / ops call:

```http
POST https://www.getquickscribe.com/api/medical/cardcom/run-renewals
X-Medical-Billing-Secret: <random-secret>
Content-Type: application/json

{"limit": 50}
```

(`X-Billing-Secret` with the same value is also accepted.)

For every due account, the endpoint:

1. Charges the monthly plan.
2. Adds accrued overage at ₪6/hour.
3. Starts the next billing cycle and resets current usage only after a successful charge.
4. Marks the subscription `past_due` after a failed charge.

The partial unique index on user, payment kind, and billing-cycle **end** prevents duplicate renewal charges for the same closed period when the cron request is retried. Apply `migrations/fix_medical_renewal_unique_cycle_end.sql`.

## 4. Medical client backend (extension / Windows helper)

Standalone medical clients share `/api/medical/client/v1/*` with the website pipeline.
See [medical-extension-backend.md](medical-extension-backend.md).

Set approved Chrome extension IDs (comma-separated) for `chrome-extension://` origins
and Socket.IO payloads with `"client": "extension"`:

```text
MEDICAL_EXTENSION_IDS=<extension-id-1>,<extension-id-2>
```

Desktop Windows helper requests omit Origin and authenticate with Bearer only; they do
not need an entry in `MEDICAL_EXTENSION_IDS`.

## 5. Production checks

- Complete a hosted Cardcom sandbox checkout and confirm that `GetLpResult` returns a reusable token and expiry.
- Run the renewal endpoint against a due sandbox account.
- Verify that a signed-out `/medical` user cannot presign an upload, trigger processing, start live transcription, or warm the medical endpoint.
- Verify that `/` and `/en` still allow the regular anonymous transcription flow.

## 6. Invoices (tax invoice + receipt)

Medical checkout now attaches a Cardcom `Document` (`TaxInvoiceAndReceipt`) and emails it to the doctor (`CARDCOM_INVOICE_EMAIL`, default on). The doctor is asked for **ת.ז. / ח.פ.** and **ישוב** before Cardcom redirect — same modal as regular credit purchases.

Apply `migrations/add_medical_invoice_columns.sql` so `invoice_number` / `invoice_url` persist on `medical_subscription_payments`.

Apply `migrations/add_medical_payment_failure_reason.sql` so failed renewals store Cardcom `ResponseCode` + Description on `failure_reason`.

Apply `migrations/add_medical_payment_card_last_four.sql` so each payment can store the card last-4 digits.

Apply `migrations/add_medical_payment_kind_card_update.sql` so doctors can replace the saved card (`payment_kind = card_update`) without changing plan. UI: profile menu → **Update card** → `POST /api/medical/cardcom/update-card` (Cardcom `CreateTokenOnly`). Confirm uses the existing `confirm-subscription` path; if the account was `past_due`, verification also retries the monthly renewal.

Apply `migrations/fix_medical_renewal_unique_allow_failed_retry.sql` so a failed renewal does not block the next cron retry for the same billing cycle.

Apply `migrations/fix_medical_renewal_unique_cycle_end.sql` so renewals are idempotent per closed cycle end (not start).

Ops also get the same “payment received” email as regular Cardcom purchases.

### Issue an invoice for a charge that already completed without a document

You need the doctor's ID/company number and city:

```http
POST /api/medical/cardcom/issue-invoice
X-Medical-Billing-Secret: <MEDICAL_BILLING_CRON_SECRET>
Content-Type: application/json

{
  "order_id": "qs_med_4839ce6ea6ec4003a0f07c524290ba7b",
  "tax_id": "123456789",
  "city": "תל אביב"
}
```

Or locally with production env:

```text
python scripts/issue_medical_invoice.py --order-id qs_med_... --tax-id 123456789 --city "תל אביב"
```
