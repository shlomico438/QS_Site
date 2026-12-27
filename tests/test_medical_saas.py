from datetime import datetime, timedelta, timezone

from medical_saas import (
    _cardcom_token_info,
    _medical_timestamps_equal,
    medical_account_public,
    medical_billing_interval,
    medical_checkout_quote,
    medical_cycle_end,
    medical_entitlement,
    normalize_default_signature,
)


NOW = datetime(2026, 7, 28, 10, 0, tzinfo=timezone.utc)


def _account(**overrides):
    row = {
        "subscription_plan": "trial",
        "subscription_status": "trialing",
        "trial_expires_at": (NOW + timedelta(days=10)).isoformat(),
        "billing_cycle_ends_at": (NOW + timedelta(days=10)).isoformat(),
        "included_seconds": 30 * 3600,
        "current_period_usage_seconds": 0,
    }
    row.update(overrides)
    return row


def test_medical_account_requires_onboarding():
    state = medical_entitlement(None, NOW)
    assert state["allowed"] is False
    assert state["onboardingRequired"] is True


def test_active_trial_is_allowed():
    state = medical_entitlement(_account(), NOW)
    assert state["allowed"] is True
    assert state["reason"] == "trial_active"


def test_expired_trial_is_blocked():
    state = medical_entitlement(
        _account(trial_expires_at=(NOW - timedelta(seconds=1)).isoformat()),
        NOW,
    )
    assert state["allowed"] is False
    assert state["reason"] == "trial_expired"


def test_trial_stops_at_thirty_hours():
    state = medical_entitlement(
        _account(current_period_usage_seconds=30 * 3600),
        NOW,
    )
    assert state["allowed"] is False
    assert state["reason"] == "trial_usage_exhausted"


def test_paid_plan_allows_metered_overage():
    state = medical_entitlement(
        _account(
            subscription_plan="starter",
            subscription_status="active",
            current_period_usage_seconds=31 * 3600,
        ),
        NOW,
    )
    assert state["allowed"] is True
    assert state["reason"] == "subscription_active"


def test_paid_plan_stays_allowed_during_renewal_grace():
    """Cycle end alone must not lock the doctor before the daily token charge runs."""
    state = medical_entitlement(
        _account(
            subscription_plan="professional",
            subscription_status="active",
            billing_cycle_ends_at=(NOW - timedelta(hours=1)).isoformat(),
        ),
        NOW,
    )
    assert state["allowed"] is True
    assert state["reason"] == "subscription_active"


def test_paid_plan_blocks_after_unrenewed_grace():
    state = medical_entitlement(
        _account(
            subscription_plan="professional",
            subscription_status="active",
            billing_cycle_ends_at=(NOW - timedelta(hours=37)).isoformat(),
        ),
        NOW,
    )
    assert state["allowed"] is False
    assert state["reason"] == "billing_cycle_expired"


def test_cardcom_token_fields_are_normalized():
    token = _cardcom_token_info(
        {
            "TokenInfo": {
                "Token": "token-id",
                "CardValidityMonth": "7",
                "CardValidityYear": "2029",
                "CardNumEnd": "1234",
            }
        }
    )
    assert token == {
        "token": "token-id",
        "validity_mmyy": "0729",
        "last_four": "1234",
    }


def test_cardcom_token_parses_masked_card_number():
    token = _cardcom_token_info(
        {
            "Token": "token-id",
            "CardValidityMonth": "02",
            "CardValidityYear": "2029",
            "CardNumber": "4580********4242",
        }
    )
    assert token["last_four"] == "4242"


def test_cardcom_token_parses_current_get_lp_result_fields():
    token = _cardcom_token_info(
        {
            "TokenInfo": {
                "Token": "token-id",
                "TokenExDate": "20290401",
            },
            "TranzactionInfo": {
                "CardMonth": 4,
                "CardYear": 2029,
                "Last4CardDigitsString": "0123",
            },
        }
    )
    assert token == {
        "token": "token-id",
        "validity_mmyy": "0429",
        "last_four": "0123",
    }


def test_cardcom_token_pads_integer_last_four():
    token = _cardcom_token_info(
        {
            "Token": "token-id",
            "CardMonth": 4,
            "CardYear": 2029,
            "Last4CardDigits": 123,
        }
    )
    assert token["last_four"] == "0123"


def test_cardcom_token_prefers_tokef_over_card_validity_and_token_ex():
    token = _cardcom_token_info(
        {
            "Token": "token-id",
            "CardValidityMonth": "03",
            "CardValidityYear": "2029",
            "TokenExDate": "20290301",
            "ExtShvaParams": {"Tokef_30": "0229", "CardNumber5": "9876"},
        }
    )
    assert token["validity_mmyy"] == "0229"
    assert token["last_four"] == "9876"


def test_cardcom_token_uses_card_validity_before_token_ex_date():
    token = _cardcom_token_info(
        {
            "Token": "token-id",
            "CardValidityMonth": "02",
            "CardValidityYear": "2029",
            "TokenExDate": "20290301",
        }
    )
    assert token["validity_mmyy"] == "0229"


def test_cardcom_token_does_not_mix_card_year_with_token_ex_month():
    # Old bug: year from CardValidity + month from TokenExDate → wrong MMYY.
    token = _cardcom_token_info(
        {
            "Token": "token-id",
            "CardValidityYear": "2029",
            "TokenExDate": "20290301",
        }
    )
    assert token["validity_mmyy"] == "0329"  # full TokenExDate fallback only


def test_trial_account_public_exposes_period_usage():
    public = medical_account_public(_account(current_period_usage_seconds=90 * 60))
    assert public["allowed"] is True
    assert public["isMedicalUser"] is True
    assert public["subscriptionPlan"] == "trial"
    assert public["usageSeconds"] == 90 * 60
    assert public["usageHours"] == 1.5
    assert public["remainingHours"] == 28.5
    assert public["dictateOnly"] is False
    assert public["webClinicalWorkflow"] is True


def test_expired_trial_still_flags_medical_user():
    public = medical_account_public(
        _account(trial_expires_at=(NOW - timedelta(seconds=1)).isoformat())
    )
    assert public["allowed"] is False
    assert public["isMedicalUser"] is True
    assert public["onboardingRequired"] is False


def test_paid_account_public_exposes_update_card_flag():
    public = medical_account_public(
        _account(
            user_id="00000000-0000-0000-0000-000000000001",
            subscription_plan="starter",
            subscription_status="active",
            included_seconds=30 * 3600,
        )
    )
    assert public["canUpdateCard"] is True
    assert public.get("cardLastFour") in (None, "")

    trial = medical_account_public(_account())
    assert trial["canUpdateCard"] is False


def test_normalize_default_signature_preserves_line_breaks():
    assert normalize_default_signature("  ד\"ר כהן  ") == "ד\"ר כהן"
    assert normalize_default_signature("בברכה,\r\nד\"ר כהן") == "בברכה,\nד\"ר כהן"
    assert normalize_default_signature(None) == ""
    assert len(normalize_default_signature("א" * 800)) == 500


def test_professional_yearly_is_the_default_price():
    yearly = medical_checkout_quote("professional")
    assert yearly["interval"] == "year"
    assert yearly["amount_ils"] == 125 * 12
    assert yearly["unlimited_hours"] is True
    monthly = medical_checkout_quote("professional", "month")
    assert monthly["amount_ils"] == 139


def test_dictate_only_yearly_default_and_monthly():
    yearly = medical_checkout_quote("starter")
    assert yearly["interval"] == "year"
    assert yearly["amount_ils"] == 90 * 12
    assert yearly["unlimited_hours"] is True
    monthly = medical_checkout_quote("starter", "month")
    assert monthly["interval"] == "month"
    assert monthly["amount_ils"] == 99
    assert monthly["unlimited_hours"] is True


def test_dictate_only_plan_is_helper_not_web_clinic():
    from medical_saas import medical_plan_capabilities

    starter = medical_plan_capabilities("starter")
    assert starter["dictateOnly"] is True
    assert starter["webClinicalWorkflow"] is False
    assert starter["clinicalSummaryApi"] is False
    assert starter["helperDictate"] is True

    pro = medical_plan_capabilities("professional")
    assert pro["dictateOnly"] is False
    assert pro["webClinicalWorkflow"] is True

    trial = medical_plan_capabilities("trial")
    assert trial["dictateOnly"] is False
    assert trial["webClinicalWorkflow"] is True
    assert trial["clinicalSummaryApi"] is True


def test_dictate_only_account_public_exposes_capabilities():
    public = medical_account_public(
        _account(
            subscription_plan="starter",
            subscription_status="active",
            billing_cycle_started_at="2026-01-01T00:00:00Z",
            billing_cycle_ends_at="2027-01-01T00:00:00Z",
            included_seconds=2_000_000_000,
        )
    )
    assert public["allowed"] is True
    assert public["dictateOnly"] is True
    assert public["webClinicalWorkflow"] is False
    assert public["unlimitedHours"] is True


def test_clinic_is_per_doctor_from_three():
    yearly = medical_checkout_quote("clinic", "year", 3)
    assert yearly["amount_ils"] == 179 * 12 * 3
    assert yearly["seats"] == 3
    monthly = medical_checkout_quote("clinic", "month", 4)
    assert monthly["amount_ils"] == 215 * 4
    try:
        medical_checkout_quote("clinic", "month", 2)
    except ValueError as exc:
        assert "3" in str(exc)
    else:
        raise AssertionError("clinic below 3 doctors should be rejected")


def test_yearly_cycle_is_twelve_months():
    start = datetime(2026, 1, 31, tzinfo=timezone.utc)
    assert medical_cycle_end(start, "year") == datetime(2027, 1, 31, tzinfo=timezone.utc)
    assert medical_cycle_end(start, "month") == datetime(2026, 2, 28, tzinfo=timezone.utc)


def test_billing_interval_follows_a_year_long_cycle():
    account = _account(
        subscription_plan="professional",
        billing_cycle_started_at="2026-01-01T00:00:00Z",
        billing_cycle_ends_at="2027-01-01T00:00:00Z",
    )
    assert medical_billing_interval(account) == "year"


def test_unlimited_plan_hides_the_hour_cap():
    public = medical_account_public(
        _account(
            subscription_plan="professional",
            subscription_status="active",
            included_seconds=60 * 3600,
            overage_seconds=5 * 3600,
        )
    )
    assert public["unlimitedHours"] is True
    assert public["overageSeconds"] == 0
    assert public["includedHours"] is None


def test_medical_invoice_description_is_hebrew():
    from cardcom_payments import _cardcom_medical_invoice_description

    text = _cardcom_medical_invoice_description("starter", 0, True, unlimited=True)
    assert "Dictate only" in text
    assert "ללא הגבלת שעות" in text
    assert "QuickScribe Medical" in text


def test_medical_timestamps_equal_tolerates_format():
    assert _medical_timestamps_equal(
        "2026-11-12 11:42:25.850066+00",
        "2026-11-12T11:42:25.850066+00:00",
    )
    assert not _medical_timestamps_equal(
        "2026-11-12 11:42:25.850066+00",
        "2026-11-13 11:42:25.850066+00",
    )


def test_dictate_only_accepts_installed_windows_helper_without_client_header():
    """Installed helpers omit Origin, User-Agent, and X-QS-Client on backup upload."""
    from flask import Flask

    from medical_saas import medical_is_windows_helper_request, medical_web_clinical_denied

    app = Flask(__name__)
    starter = {"subscription_plan": "starter"}
    professional = {"subscription_plan": "professional"}

    with app.test_request_context(
        "/api/sign-s3",
        method="POST",
        headers={"Origin": "https://www.getquickscribe.com", "User-Agent": "Mozilla/5.0"},
    ):
        assert medical_is_windows_helper_request({"isMedical": True}) is False
        denied = medical_web_clinical_denied(starter, {"isMedical": True})
        assert denied is not None
        assert denied[1] == 403
        assert denied[0].get_json()["error"] == "dictate_only_helper_required"
        assert medical_web_clinical_denied(professional, {"isMedical": True}) is None

    with app.test_request_context(
        "/api/sign-s3",
        method="POST",
        headers={"User-Agent": "Mozilla/5.0 Chrome/120.0.0.0"},
    ):
        # Chrome extension workers can omit Origin.
        assert medical_is_windows_helper_request({"isMedical": True}) is False
        denied = medical_web_clinical_denied(starter, {"isMedical": True})
        assert denied is not None
        assert denied[1] == 403

    with app.test_request_context("/api/sign-s3", method="POST", headers={}):
        assert medical_is_windows_helper_request({"isMedical": True, "language": "he"}) is True
        assert medical_web_clinical_denied(starter, {"isMedical": True}) is None

    with app.test_request_context(
        "/api/sign-s3",
        method="POST",
        headers={"X-QS-Client": "windows_helper", "Origin": "https://www.getquickscribe.com"},
    ):
        assert medical_is_windows_helper_request({}) is True

    with app.test_request_context(
        "/socket.io/",
        headers={"Origin": "https://www.getquickscribe.com", "User-Agent": "Mozilla/5.0"},
    ):
        assert medical_is_windows_helper_request({"client": "windows_helper"}) is True


def test_pilot_clinical_workflow_is_not_helper_gated():
    from flask import Flask

    from medical_saas import medical_web_clinical_denied

    app = Flask(__name__)
    pilot = {"subscription_plan": "trial"}
    professional = {"subscription_plan": "professional"}
    clinic = {"subscription_plan": "clinic"}
    with app.test_request_context(
        "/api/sign-s3",
        method="POST",
        headers={"Origin": "https://www.getquickscribe.com", "User-Agent": "Mozilla/5.0"},
    ):
        assert medical_web_clinical_denied(pilot, {"isMedical": True}) is None
        assert medical_web_clinical_denied(professional, {"isMedical": True}) is None
        assert medical_web_clinical_denied(clinic, {"isMedical": True}) is None
        assert medical_web_clinical_denied({"subscription_plan": ""}, {"isMedical": True}) is None


def test_create_subscription_builds_return_url_without_shadowing_quote(monkeypatch):
    """Plan checkout must keep urllib.parse.quote available for the Cardcom return URL."""
    from flask import Flask

    import cardcom_payments
    import medical_saas

    app = Flask(__name__)
    medical_saas.register_medical_saas_routes(app)

    class FakeSiteApp:
        def _supabase_auth_user_from_request(self):
            return {"id": "doctor-checkout-1"}

    inserted = {}

    def fake_insert(row):
        inserted.update(row)
        return row

    monkeypatch.setattr(medical_saas, "_sa", lambda: FakeSiteApp())
    monkeypatch.setattr(medical_saas, "_medical_account_get", lambda _uid: {"subscription_plan": "trial"})
    monkeypatch.setattr(medical_saas, "_medical_payment_insert", fake_insert)
    monkeypatch.setattr(cardcom_payments, "_simulation_mode", lambda: True)
    monkeypatch.setattr(cardcom_payments, "_cardcom_enabled", lambda: True)

    client = app.test_client()
    response = client.post(
        "/api/medical/cardcom/create-subscription",
        json={
            "plan": "professional",
            "billing_interval": "year",
            "seats": 1,
            "invoice_tax_id": "123456789",
            "invoice_city": "Haifa",
        },
    )
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["simulation"] is True
    assert payload["orderId"].startswith("qs_med_")
    assert "medical_cardcom_success=1" in payload["url"]
    assert payload["orderId"] in payload["url"]
    assert inserted["plan"] == "professional"
    assert inserted["billing_interval"] == "year"
