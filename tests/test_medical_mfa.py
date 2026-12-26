import base64
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import medical_audit
import medical_mfa


def _fake_jwt(aal="aal2", sub="doctor-1"):
    def b64(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode("ascii")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{b64({'alg': 'none'})}.{b64({'aal': aal, 'sub': sub})}.sig"


class MedicalMfaUnitTests(unittest.TestCase):
    def setUp(self):
        medical_mfa.reset_mfa_state_for_tests()

    def tearDown(self):
        medical_mfa.reset_mfa_state_for_tests()

    def test_aal1_token_is_not_enough(self):
        medical_mfa.record_success("doctor-1")
        allowed, reason = medical_mfa.stored_access_allowed("doctor-1", _fake_jwt("aal1"))
        self.assertFalse(allowed)
        self.assertEqual(reason, "aal2_required")

    def test_aal2_without_recent_success_is_denied(self):
        allowed, reason = medical_mfa.stored_access_allowed("doctor-1", _fake_jwt("aal2"))
        self.assertFalse(allowed)
        self.assertEqual(reason, "aal2_required")

    def test_aal2_expires_after_12_hours(self):
        medical_mfa.save_state(
            "doctor-1",
            {
                "mfa_verified_at": (datetime.now(timezone.utc) - timedelta(hours=13)).isoformat(),
                "fail_count": 0,
                "locked_until": None,
            },
        )
        allowed, reason = medical_mfa.stored_access_allowed("doctor-1", _fake_jwt("aal2"))
        self.assertFalse(allowed)
        self.assertEqual(reason, "aal2_required")

    def test_tenth_failure_locks(self):
        state = {}
        for _ in range(10):
            state = medical_mfa.record_failure("doctor-1")
        self.assertEqual(state["fail_count"], 10)
        self.assertGreater(medical_mfa.lock_remaining_seconds(state), 0)

    def test_qr_svg_becomes_data_url(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="#000"/></svg>'
        url = medical_mfa.qr_code_data_url(svg)
        self.assertTrue(url.startswith("data:image/svg+xml;charset=utf-8,"))
        self.assertNotIn("<svg", url)
        self.assertIn("%3Csvg", url)

    def test_success_clears_failures(self):
        for _ in range(3):
            medical_mfa.record_failure("doctor-1")
        state = medical_mfa.record_success("doctor-1")
        self.assertEqual(state["fail_count"], 0)
        self.assertTrue(medical_mfa.unlock_is_fresh(state))


class MedicalMfaRouteTests(unittest.TestCase):
    def setUp(self):
        self._env = patch.dict(
            os.environ,
            {
                "SIMULATION_MODE": "true",
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_SERVICE_ROLE_KEY": "service-role-test",
                "MEDICAL_MFA_ADMIN_SECRET": "admin-secret-test",
            },
            clear=False,
        )
        self._env.start()
        import siteapp
        self.siteapp = siteapp
        self.client = siteapp.app.test_client()
        medical_mfa.reset_mfa_state_for_tests()
        medical_audit.reset_audit_for_tests()

    def tearDown(self):
        medical_mfa.reset_mfa_state_for_tests()
        self._env.stop()

    def _doctor(self):
        return patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "medical_saas._medical_account_get", return_value={"user_id": "doctor-1"}
        )

    def test_recordings_require_auth(self):
        res = self.client.get("/api/medical/recordings")
        self.assertEqual(res.status_code, 401)

    def test_recordings_aal1_denied(self):
        user_patch, account_patch = self._doctor()
        with user_patch, account_patch:
            res = self.client.get(
                "/api/medical/recordings",
                headers={"Authorization": "Bearer " + _fake_jwt("aal1")},
            )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json().get("code"), "aal2_required")

    def test_recordings_aal2_success(self):
        medical_mfa.record_success("doctor-1")
        user_patch, account_patch = self._doctor()
        with user_patch, account_patch, patch.object(self.siteapp, "_list_jobs_for_user", return_value=[]):
            res = self.client.get(
                "/api/medical/recordings",
                headers={"Authorization": "Bearer " + _fake_jwt("aal2")},
            )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json().get("jobs"), [])

    def test_expired_aal2_denied_on_history(self):
        medical_mfa.save_state(
            "doctor-1",
            {
                "mfa_verified_at": (datetime.now(timezone.utc) - timedelta(hours=13)).isoformat(),
                "fail_count": 0,
                "locked_until": None,
            },
        )
        user_patch, account_patch = self._doctor()
        with user_patch, account_patch:
            res = self.client.get(
                "/api/medical/patient-history?patient_id_number=111111111",
                headers={"Authorization": "Bearer " + _fake_jwt("aal2")},
            )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json().get("code"), "aal2_required")

    def test_tenth_failed_verify_locks(self):
        user_patch, account_patch = self._doctor()
        factor = {"id": "factor-1", "factor_type": "totp", "status": "verified"}
        with user_patch, account_patch, patch.object(
            self.siteapp, "_medical_mfa_user_payload", return_value={"factors": [factor]}
        ), patch.object(medical_mfa, "challenge_and_verify", return_value=(None, "invalid_code")):
            last = None
            for _ in range(10):
                last = self.client.post(
                    "/api/medical/mfa/verify",
                    json={"code": "000000"},
                    headers={"Authorization": "Bearer " + _fake_jwt("aal1")},
                )
        self.assertEqual(last.status_code, 429)
        self.assertEqual(last.get_json().get("code"), "mfa_locked")
        with user_patch, account_patch, patch.object(
            self.siteapp, "_medical_mfa_user_payload", return_value={"factors": [factor]}
        ):
            locked = self.client.post(
                "/api/medical/mfa/verify",
                json={"code": "123456"},
                headers={"Authorization": "Bearer " + _fake_jwt("aal1")},
            )
        self.assertEqual(locked.status_code, 429)

    def test_successful_verify_resets_failures(self):
        medical_mfa.record_failure("doctor-1")
        medical_mfa.record_failure("doctor-1")
        user_patch, account_patch = self._doctor()
        factor = {"id": "factor-1", "factor_type": "totp", "status": "verified"}
        tokens = {"access_token": _fake_jwt("aal2"), "refresh_token": "refresh"}
        with user_patch, account_patch, patch.object(
            self.siteapp, "_medical_mfa_user_payload", return_value={"factors": [factor]}
        ), patch.object(medical_mfa, "challenge_and_verify", return_value=(tokens, "")):
            res = self.client.post(
                "/api/medical/mfa/verify",
                json={"code": "123456"},
                headers={"Authorization": "Bearer " + _fake_jwt("aal1")},
            )
        self.assertEqual(res.status_code, 200)
        state = medical_mfa.load_state("doctor-1")
        self.assertEqual(state["fail_count"], 0)
        self.assertTrue(medical_mfa.unlock_is_fresh(state))

    def test_pending_enroll_does_not_rotate_factor(self):
        user_patch, account_patch = self._doctor()
        pending = {"id": "factor-pending", "factor_type": "totp", "status": "unverified"}
        with user_patch, account_patch, patch.object(
            self.siteapp, "_medical_mfa_user_payload", return_value={"factors": [pending]}
        ), patch.object(medical_mfa, "unenroll_factor") as unenroll, patch.object(
            medical_mfa, "enroll_totp"
        ) as enroll:
            res = self.client.post(
                "/api/medical/mfa/enroll",
                json={},
                headers={"Authorization": "Bearer " + _fake_jwt("aal1")},
            )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body.get("pending"))
        self.assertEqual(body.get("factor_id"), "factor-pending")
        unenroll.assert_not_called()
        enroll.assert_not_called()

    def test_self_reset_refused_at_aal1(self):
        user_patch, account_patch = self._doctor()
        with user_patch, account_patch:
            res = self.client.post(
                "/api/medical/mfa/reset",
                json={},
                headers={"Authorization": "Bearer " + _fake_jwt("aal1")},
            )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json().get("code"), "aal2_required")

    def test_self_reset_allowed_after_aal2(self):
        medical_mfa.record_success("doctor-1")
        user_patch, account_patch = self._doctor()
        factor = {"id": "factor-1", "factor_type": "totp", "status": "verified"}
        with user_patch, account_patch, patch.object(
            self.siteapp, "_medical_mfa_user_payload", return_value={"factors": [factor]}
        ), patch.object(medical_mfa, "unenroll_factor", return_value=True):
            res = self.client.post(
                "/api/medical/mfa/reset",
                json={},
                headers={"Authorization": "Bearer " + _fake_jwt("aal2")},
            )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json().get("reset"))
        allowed, _reason = medical_mfa.stored_access_allowed("doctor-1", _fake_jwt("aal2"))
        self.assertFalse(allowed)

    def test_admin_reset_requires_secret(self):
        res = self.client.post("/api/medical/mfa/admin-reset", json={"user_id": "doctor-1"})
        self.assertEqual(res.status_code, 403)

    def test_admin_reset_clears_state(self):
        medical_mfa.record_success("doctor-1")
        factor = {"id": "factor-1", "factor_type": "totp", "status": "verified"}
        with patch.object(self.siteapp, "_supabase_admin_get_user", return_value={"factors": [factor]}), patch.object(
            medical_mfa, "admin_delete_factor", return_value=True
        ):
            res = self.client.post(
                "/api/medical/mfa/admin-reset",
                json={"user_id": "doctor-1", "approved_by": "support"},
                headers={"X-QS-MFA-Admin-Secret": "admin-secret-test"},
            )
        self.assertEqual(res.status_code, 200)
        allowed, _reason = medical_mfa.stored_access_allowed("doctor-1", _fake_jwt("aal2"))
        self.assertFalse(allowed)
