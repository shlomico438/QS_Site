import base64
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

import medical_audit
import medical_mfa
import medical_phi


ROOT = Path(__file__).resolve().parents[1]


def _fake_jwt(aal="aal2", sub="doctor-1"):
    def b64(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode("ascii")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{b64({'alg': 'none'})}.{b64({'aal': aal, 'sub': sub})}.sig"


class MedicalAuditTests(unittest.TestCase):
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

    def _row(self, job_id, patient_id, name="Patient"):
        sealed = medical_phi.seal_medical_metadata(
            {"visit_date": "2026-12-20", "kind": "recording"},
            patient_name=name,
            patient_id_number=patient_id,
        )
        return {
            "id": job_id,
            "created_at": "2026-12-20T10:00:00Z",
            "input_s3_key": f"raw-audio/users/doctor-1/{job_id}.webm",
            "result_s3_key": f"transcripts/users/doctor-1/{job_id}.json",
            "runpod_job_id": job_id,
            "status": "processed",
            "metadata": sealed,
        }

    def _doctor(self):
        return patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch(
            "medical_saas._medical_account_get", return_value={"user_id": "doctor-1"}
        )

    def test_history_open_writes_approved_row_without_clinical_text(self):
        rows = [self._row("job-new", "111111111", "Same")]
        user_patch, account_patch = self._doctor()
        with user_patch, account_patch, patch.object(self.siteapp, "_list_jobs_for_user", return_value=rows):
            res = self.client.get(
                "/api/medical/patient-history?patient_id_number=111111111",
                headers={**self._auth("aal2"), "X-Forwarded-For": "203.0.113.9"},
            )
        self.assertEqual(res.status_code, 200)
        audit_rows = medical_audit.memory_rows()
        self.assertEqual(len(audit_rows), 1)
        row = audit_rows[0]
        self.assertEqual(row["doctor_id"], "doctor-1")
        self.assertEqual(row["patient_id"], "111111111")
        self.assertEqual(row["action"], "open")
        self.assertEqual(row["result"], "approved")
        self.assertEqual(row["ip"], "203.0.113.9")
        dumped = json.dumps(row)
        self.assertNotIn("Same", dumped)
        self.assertNotIn("transcript", dumped)
        self.assertNotIn("patient_name", dumped)

    def test_history_aal1_writes_denied_row(self):
        user_patch, account_patch = self._doctor()
        with user_patch, account_patch:
            res = self.client.get(
                "/api/medical/patient-history?patient_id_number=111111111",
                headers={**self._auth("aal1"), "X-Forwarded-For": "203.0.113.9"},
            )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res.get_json().get("code"), "aal2_required")
        audit_rows = medical_audit.memory_rows()
        self.assertEqual(len(audit_rows), 1)
        row = audit_rows[0]
        self.assertEqual(row["doctor_id"], "doctor-1")
        self.assertEqual(row["patient_id"], "111111111")
        self.assertEqual(row["action"], "open")
        self.assertEqual(row["result"], "denied")
        self.assertEqual(row["ip"], "203.0.113.9")

    def test_medical_delete_writes_row_before_job_is_gone(self):
        job = self._row("job-del", "111111111", "Same")
        seen = {"delete_logged": False}

        def fake_delete(_url, _headers, _user_id, job_ids):
            seen["delete_logged"] = any(
                row.get("action") == "delete" and row.get("job_id") == "job-del"
                for row in medical_audit.memory_rows()
            )
            return list(job_ids)

        with patch.object(self.siteapp, "_supabase_user_id_from_request", return_value="doctor-1"), patch.object(
            self.siteapp, "_supabase_fetch_jobs_for_delete", return_value=[job]
        ), patch.object(
            self.siteapp, "_collect_s3_keys_for_job_rows", return_value=(set(), None)
        ), patch.object(
            self.siteapp, "_delete_s3_keys_batch", return_value=0
        ), patch.object(
            self.siteapp, "_supabase_delete_jobs_by_ids", side_effect=fake_delete
        ):
            res = self.client.delete(
                "/recording/job-del",
                headers={**self._auth("aal2"), "X-Forwarded-For": "203.0.113.9"},
            )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(seen["delete_logged"])
        audit_rows = [row for row in medical_audit.memory_rows() if row.get("action") == "delete"]
        self.assertEqual(len(audit_rows), 1)
        row = audit_rows[0]
        self.assertEqual(row["doctor_id"], "doctor-1")
        self.assertEqual(row["patient_id"], "111111111")
        self.assertEqual(row["result"], "approved")
        self.assertNotIn("Same", json.dumps(row))

    def test_migration_rejects_update_and_delete(self):
        sql = (ROOT / "migrations" / "add_audit_log.sql").read_text(encoding="utf-8")
        self.assertIn("BEFORE UPDATE OR DELETE ON public.audit_log", sql)
        self.assertIn("audit_log is append-only", sql)
        self.assertIn("ENABLE ROW LEVEL SECURITY", sql)
        self.assertFalse(hasattr(medical_audit, "update_event"))
        self.assertFalse(hasattr(medical_audit, "delete_event"))
        calls = []

        class FakeResponse:
            status_code = 201

        def fake_http(method, url, **kwargs):
            calls.append((method, url, kwargs.get("json")))
            return FakeResponse()

        medical_audit._MEMORY_ONLY = False
        try:
            ok = medical_audit.write_event(
                doctor_id="doctor-1",
                action="open",
                result="approved",
                ip="203.0.113.9",
                patient_id="111111111",
                http_request=fake_http,
            )
        finally:
            medical_audit.reset_audit_for_tests()
        self.assertTrue(ok)
        self.assertEqual(calls[0][0], "POST")
        self.assertTrue(str(calls[0][1]).endswith("/rest/v1/audit_log"))
        payload = calls[0][2]
        self.assertEqual(set(payload), {"doctor_id", "patient_id", "job_id", "action", "result", "ip"})
        self.assertNotIn("patient_name", payload)
        self.assertNotIn("transcript", payload)


if __name__ == "__main__":
    unittest.main()
