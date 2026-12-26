import base64
import json
import os
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

import medical_audit
import medical_mfa
import medical_phi


def _fake_jwt(aal="aal2", sub="doctor-1"):
    def b64(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode("ascii")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{b64({'alg': 'none'})}.{b64({'aal': aal, 'sub': sub})}.sig"


class MedicalPatientHistoryTests(unittest.TestCase):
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
        self.siteapp._JOBS_KIND_COLUMN["ok"] = False
        self.client = siteapp.app.test_client()
        medical_mfa.reset_mfa_state_for_tests()
        medical_audit.reset_audit_for_tests()

    def tearDown(self):
        medical_phi.reset_phi_crypto_for_tests()
        medical_mfa.reset_mfa_state_for_tests()
        self._env.stop()

    def _auth(self, aal="aal2"):
        if aal == "aal2":
            medical_mfa.record_success("doctor-1")
        return {"Authorization": "Bearer " + _fake_jwt(aal)}

    def _row(self, job_id, patient_id, visit_date, created_at, name="Patient"):
        sealed = medical_phi.seal_medical_metadata(
            {"visit_date": visit_date, "kind": "recording"},
            patient_name=name,
            patient_id_number=patient_id,
        )
        return {
            "id": job_id,
            "created_at": created_at,
            "input_s3_key": f"raw-audio/users/doctor-1/{job_id}.webm",
            "result_s3_key": f"transcripts/users/doctor-1/{job_id}.json",
            "runpod_job_id": job_id,
            "status": "processed",
            "metadata": sealed,
        }

    def test_history_requires_auth(self):
        res = self.client.get("/api/medical/patient-history?patient_id_number=123")
        self.assertEqual(res.status_code, 401)

    def test_history_requires_medical_account(self):
        with patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "medical_saas._medical_account_get", return_value=None
        ):
            res = self.client.get(
                "/api/medical/patient-history?patient_id_number=123456789",
                headers=self._auth("aal2"),
            )
        self.assertEqual(res.status_code, 403)

    def test_history_aal1_is_denied(self):
        with patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "medical_saas._medical_account_get", return_value={"user_id": "doctor-1"}
        ):
            res = self.client.get(
                "/api/medical/patient-history?patient_id_number=111111111",
                headers=self._auth("aal1"),
            )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json().get("code"), "aal2_required")

    def test_history_returns_only_matching_patient_newest_first(self):
        rows = [
            self._row("job-old", "111111111", "2026-12-01", "2026-12-01T10:00:00Z", "Same"),
            self._row("job-new", "111111111", "2026-12-20", "2026-12-20T10:00:00Z", "Same"),
            self._row("job-other", "222222222", "2026-12-21", "2026-12-21T10:00:00Z", "Other"),
        ]
        with patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "medical_saas._medical_account_get", return_value={"user_id": "doctor-1"}
        ), patch.object(self.siteapp, "_list_jobs_for_user", return_value=rows):
            res = self.client.get(
                "/api/medical/patient-history?patient_id_number=111111111",
                headers=self._auth("aal2"),
            )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        ids = [job["id"] for job in body["jobs"]]
        self.assertEqual(ids, ["job-new", "job-old"])
        self.assertEqual(body["patient_name"], "Same")
        dumped = str(body)
        self.assertNotIn("qs1:", dumped)
        self.assertNotIn("222222222", dumped)
        self.assertNotIn("Other", dumped)

    def test_detail_hides_other_doctors_job(self):
        with patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "medical_saas._medical_account_get", return_value={"user_id": "doctor-1"}
        ), patch.object(self.siteapp, "_get_owned_job_row", return_value=None):
            res = self.client.get(
                "/api/medical/patient-history/job-other",
                headers=self._auth("aal2"),
            )
        self.assertEqual(res.status_code, 404)

    def test_detail_returns_summary_and_transcript(self):
        row = self._row("job-new", "111111111", "2026-12-20", "2026-12-20T10:00:00Z", "Same")
        transcript = {
            "formatted": {
                "clean_transcript": "transcript text",
                "medical_chief_complaint": "cough",
                "medical_examination_transcript": "lungs clear",
                "medical_patient_recommendations": "rest",
            }
        }
        with patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "medical_saas._medical_account_get", return_value={"user_id": "doctor-1"}
        ), patch.object(self.siteapp, "_get_owned_job_row", return_value=row), patch.object(
            self.siteapp, "_load_job_clinical_payloads", return_value=(transcript, transcript)
        ):
            res = self.client.get(
                "/api/medical/patient-history/job-new",
                headers=self._auth("aal2"),
            )
        self.assertEqual(res.status_code, 200)
        job = res.get_json()["job"]
        self.assertEqual(job["transcript"], "transcript text")
        self.assertEqual(job["summary"]["chief_complaint"], "cough")
        self.assertEqual(job["kind"], "recording")
        self.assertEqual(job["event_date"], "2026-12-20")

    def test_page_renders(self):
        res = self.client.get("/medical/patients")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"patient-history-id", res.data)


class MedicalPersonalAreaRouteTests(unittest.TestCase):
    def setUp(self):
        import siteapp
        self.client = siteapp.app.test_client()

    def test_medical_personal_uses_medical_shell(self):
        res = self.client.get("/medical/personal")
        self.assertEqual(res.status_code, 200)
        html = res.data.decode("utf-8", "replace")
        self.assertIn("medical-personal-area-page", html)
        self.assertIn("/medical/personal", html)
        self.assertNotIn("nav-resources-link", html)
        self.assertNotIn("nav-free-link", html)
        self.assertNotIn("nav-accuracy-link", html)
        self.assertIn('href="/medical/personal"', html)
        self.assertIn('href="/medical/blog"', html)
        self.assertNotIn('href="/blog"', html)

    def test_english_medical_personal_uses_medical_shell(self):
        res = self.client.get("/en/medical/personal")
        self.assertEqual(res.status_code, 200)
        html = res.data.decode("utf-8", "replace")
        self.assertIn("medical-personal-area-page", html)
        self.assertIn('href="/en/medical/personal"', html)
        self.assertNotIn("nav-resources-link", html)
        self.assertIn('href="/en/medical/blog"', html)

    def test_regular_personal_keeps_regular_shell(self):
        res = self.client.get("/personal")
        self.assertEqual(res.status_code, 200)
        html = res.data.decode("utf-8", "replace")
        self.assertNotIn("medical-personal-area-page", html)
        self.assertIn("nav-resources-link", html)
        self.assertIn('href="/personal"', html)
