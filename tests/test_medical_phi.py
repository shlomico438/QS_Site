import os
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

import medical_phi


class MedicalPhiCryptoTests(unittest.TestCase):
    def setUp(self):
        self._key = Fernet.generate_key().decode("ascii")
        self._env = patch.dict(
            os.environ,
            {
                "MEDICAL_PHI_FERNET_KEY": self._key,
                "SIMULATION_MODE": "false",
            },
            clear=False,
        )
        self._env.start()
        medical_phi.reset_phi_crypto_for_tests()

    def tearDown(self):
        medical_phi.reset_phi_crypto_for_tests()
        self._env.stop()

    def test_round_trip(self):
        token = medical_phi.encrypt_phi("יונתן כהן")
        self.assertTrue(token.startswith("qs1:"))
        self.assertNotIn("יונתן", token)
        self.assertEqual(medical_phi.decrypt_phi(token), "יונתן כהן")

    def test_seal_strips_plaintext_and_patient_display_name(self):
        sealed = medical_phi.seal_medical_metadata(
            {
                "patient_name": "יונתן כהן",
                "patient_id_number": "217540343",
                "display_name": "יונתן כהן",
                "original_filename": "יונתן כהן",
                "visit_date": "2026-12-20",
                "job_id": "job_1",
            }
        )
        self.assertNotIn("patient_name", sealed)
        self.assertNotIn("patient_id_number", sealed)
        self.assertEqual(sealed["display_name"], "ביקור")
        self.assertEqual(sealed["original_filename"], "ביקור")
        self.assertEqual(sealed["visit_date"], "2026-12-20")
        self.assertTrue(str(sealed["patient_name_enc"]).startswith("qs1:"))
        self.assertTrue(str(sealed["patient_id_number_enc"]).startswith("qs1:"))
        self.assertNotIn("יונתן", str(sealed))
        self.assertNotIn("217540343", str(sealed))
        opened = medical_phi.open_patient_fields(sealed)
        self.assertEqual(opened["patient_name"], "יונתן כהן")
        self.assertEqual(opened["patient_id_number"], "217540343")

    def test_client_safe_metadata_never_returns_ciphertext(self):
        sealed = medical_phi.seal_medical_metadata(
            {"visit_date": "2026-12-20"},
            patient_name="Dana",
            patient_id_number="123456789",
        )
        safe = medical_phi.client_safe_metadata(sealed, medical=True)
        self.assertEqual(safe["patient_name"], "Dana")
        self.assertEqual(safe["patient_id_number"], "123456789")
        self.assertEqual(safe["display_name"], "Dana")
        self.assertNotIn("patient_name_enc", safe)
        self.assertNotIn("patient_id_number_enc", safe)
        self.assertFalse(str(safe.get("patient_name") or "").startswith("qs1:"))

    def test_unnamed_visit_public_label_is_bikur_not_the_date(self):
        sealed = medical_phi.seal_medical_metadata({"visit_date": "2026-12-20"})
        self.assertEqual(sealed["display_name"], "ביקור")
        self.assertEqual(sealed["visit_date"], "2026-12-20")
        legacy = dict(sealed)
        legacy["display_name"] = "2026-12-20"
        legacy["original_filename"] = "2026-12-20"
        safe = medical_phi.client_safe_metadata(legacy, medical=True)
        self.assertEqual(safe["display_name"], "ביקור")
        self.assertEqual(safe["visit_date"], "2026-12-20")
        self.assertFalse(str(safe.get("patient_name") or "").strip())

    def test_open_falls_back_to_leftover_plaintext(self):
        opened = medical_phi.open_patient_fields(
            {"patient_name": "Legacy Name", "patient_id_number": "999"}
        )
        self.assertEqual(opened["patient_name"], "Legacy Name")
        self.assertEqual(opened["patient_id_number"], "999")

    def test_key_without_base64_padding_still_decrypts(self):
        medical_phi.reset_phi_crypto_for_tests()
        trimmed = self._key[:-1] if self._key.endswith("=") else self._key
        self.assertEqual(len(trimmed), 43)
        with patch.dict(os.environ, {"MEDICAL_PHI_FERNET_KEY": trimmed}, clear=False):
            medical_phi.reset_phi_crypto_for_tests()
            token = medical_phi.encrypt_phi("Dana")
            self.assertEqual(medical_phi.decrypt_phi(token), "Dana")
            self.assertTrue(medical_phi.explicit_phi_key_configured())

    def test_production_without_key_is_not_ready(self):
        medical_phi.reset_phi_crypto_for_tests()
        with patch.dict(os.environ, {"SIMULATION_MODE": "false"}, clear=False):
            os.environ.pop("MEDICAL_PHI_FERNET_KEY", None)
            medical_phi.reset_phi_crypto_for_tests()
            self.assertFalse(medical_phi.phi_crypto_ready())
            self.assertFalse(medical_phi.explicit_phi_key_configured())


class MedicalPhiApiTests(unittest.TestCase):
    def setUp(self):
        self._key = Fernet.generate_key().decode("ascii")
        self._env = patch.dict(
            os.environ,
            {
                "MEDICAL_PHI_FERNET_KEY": self._key,
                "SIMULATION_MODE": "true",
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_SERVICE_ROLE_KEY": "service-role-test",
            },
            clear=False,
        )
        self._env.start()
        medical_phi.reset_phi_crypto_for_tests()
        import siteapp
        self.siteapp = siteapp
        self.client = siteapp.app.test_client()

    def tearDown(self):
        medical_phi.reset_phi_crypto_for_tests()
        self._env.stop()

    def test_list_requires_auth(self):
        res = self.client.get("/api/medical/recordings")
        self.assertEqual(res.status_code, 401)

    def test_list_returns_decrypted_identifiers_without_ciphertext(self):
        sealed = medical_phi.seal_medical_metadata(
            {"visit_date": "2026-12-20", "job_id": "job_med"},
            patient_name="Test Patient",
            patient_id_number="123456789",
        )
        row = {
            "id": "11111111-1111-1111-1111-111111111111",
            "created_at": "2026-12-20T10:00:00Z",
            "input_s3_key": "raw-audio/users/doctor-1/visit.webm",
            "result_s3_key": "transcripts/users/doctor-1/visit.json",
            "runpod_job_id": "job_med",
            "status": "processed",
            "metadata": sealed,
        }
        with patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "medical_saas._medical_account_get", return_value={"user_id": "doctor-1"}
        ), patch.object(
            self.siteapp, "_require_stored_mfa_or_error", return_value=None
        ), patch.object(
            self.siteapp, "_list_jobs_for_user", return_value=[row]
        ), patch.object(self.siteapp, "_audit_patient_data"):
            res = self.client.get(
                "/api/medical/recordings",
                headers={"Authorization": "Bearer test-token"},
            )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        job = body["jobs"][0]
        md = job["metadata"]
        self.assertEqual(md["patient_name"], "Test Patient")
        self.assertEqual(md["patient_id_number"], "123456789")
        self.assertNotIn("patient_name_enc", md)
        self.assertNotIn("patient_id_number_enc", md)
        dumped = str(body)
        self.assertNotIn("qs1:", dumped)

    def test_rename_writes_ciphertext_only(self):
        stored = {}

        class _Resp:
            def __init__(self, status, payload):
                self.status_code = status
                self._payload = payload
                self.text = "[]"
                self.content = b"[]"

            def json(self):
                return self._payload

        def fake_get(url, headers=None, timeout=None):
            return _Resp(200, [{
                "id": "11111111-1111-1111-1111-111111111111",
                "input_s3_key": "raw-audio/users/doctor-1/visit.webm",
                "metadata": {"visit_date": "2026-12-20"},
            }])

        def fake_patch(url, headers=None, json=None, timeout=None):
            stored["metadata"] = (json or {}).get("metadata")
            resp = _Resp(200, [{"id": "11111111-1111-1111-1111-111111111111"}])
            resp.text = "[{}]"
            return resp

        with patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "siteapp.requests.get", side_effect=fake_get
        ), patch("siteapp.requests.patch", side_effect=fake_patch):
            res = self.client.post(
                "/recording/11111111-1111-1111-1111-111111111111/rename",
                json={"new_name": "Test Patient", "patient_id_number": "123456789"},
                headers={"Authorization": "Bearer test-token"},
            )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["file_name"], "Test Patient")
        md = stored["metadata"]
        self.assertNotIn("patient_name", md)
        self.assertNotIn("patient_id_number", md)
        self.assertNotEqual(md.get("display_name"), "Test Patient")
        self.assertTrue(str(md.get("patient_name_enc") or "").startswith("qs1:"))
        self.assertEqual(medical_phi.decrypt_phi(md["patient_name_enc"]), "Test Patient")
        self.assertEqual(medical_phi.decrypt_phi(md["patient_id_number_enc"]), "123456789")
