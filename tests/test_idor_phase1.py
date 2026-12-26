"""Phase 1 IDOR checks: two doctors, fake data, local Flask client only.

Never prints patient names, patient IDs, or transcript text.
Do not point this file at production.
"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import aws_transcribe_stream
import siteapp


DOCTOR_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
DOCTOR_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
JOB_B = "job-doctor-b-owned"
KEY_B = f"raw-audio/users/{DOCTOR_B}/visit.webm"
KEY_A = f"raw-audio/users/{DOCTOR_A}/visit.webm"
GUEST_KEY = "users/anonymous/input/guest.mp4"
FORBIDDEN_MARKERS = ("patient", "transcript", "secret-note")


def _assert_denied(test, response, allowed=(401, 404)):
    test.assertIn(response.status_code, allowed)
    body = response.get_data(as_text=True).lower()
    for marker in FORBIDDEN_MARKERS:
        test.assertNotIn(marker, body)
    payload = response.get_json(silent=True) or {}
    test.assertNotIn("segments", payload)
    test.assertNotIn("jobs", payload)
    test.assertNotIn("output_url", payload)


class IdorPhase1Tests(unittest.TestCase):
    def setUp(self):
        self.client = siteapp.app.test_client()
        self._sim = siteapp.SIMULATION_MODE
        siteapp.SIMULATION_MODE = False
        self.enterContext(patch.dict(os.environ, {
            "GPU_CALLBACK_SECRET": "phase1-callback-secret",
            "MEDICAL_MFA_ADMIN_SECRET": "phase1-admin-secret",
            "MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH": "true",
        }))
        aws_transcribe_stream.reset_tokenless_audio_post_count_for_tests()
        self._cache = dict(siteapp.job_results_cache)
        self._pending = dict(siteapp.pending_job_info)
        self._row_miss = dict(siteapp._job_row_missing_until)
        self._s3_miss = dict(siteapp._job_result_s3_missing_until)
        siteapp.job_results_cache[JOB_B] = {
            "jobId": JOB_B,
            "status": "completed",
            "input_s3_key": KEY_B,
            "user_id": DOCTOR_B,
            "is_medical": True,
            "segments": [{"text": "secret-note"}],
        }
        siteapp.pending_job_info[JOB_B] = {
            "user_id": DOCTOR_B,
            "input_s3_key": KEY_B,
            "is_medical": True,
        }
        self.row_b = {
            "id": "row-b",
            "user_id": DOCTOR_B,
            "runpod_job_id": JOB_B,
            "input_s3_key": KEY_B,
            "status": "processed",
            "metadata": {},
        }

    def tearDown(self):
        siteapp.SIMULATION_MODE = self._sim
        siteapp.job_results_cache.clear()
        siteapp.job_results_cache.update(self._cache)
        siteapp.pending_job_info.clear()
        siteapp.pending_job_info.update(self._pending)
        siteapp._job_row_missing_until.clear()
        siteapp._job_row_missing_until.update(self._row_miss)
        siteapp._job_result_s3_missing_until.clear()
        siteapp._job_result_s3_missing_until.update(self._s3_miss)
        aws_transcribe_stream._SOCKETIO_BRIDGES.clear()
        aws_transcribe_stream._SOCKETIO_SESSION_OWNERS.clear()

    def _as_doctor(self, doctor_id):
        return patch.object(siteapp, "_supabase_user_id_from_request", return_value=doctor_id)

    def _b_row(self, job_id, select=None, timeout=None):
        if str(job_id) == JOB_B:
            return dict(self.row_b)
        return None

    def _owned_only_b(self, user_id, file_id):
        if str(user_id) == DOCTOR_B and str(file_id) in (JOB_B, "row-b"):
            return dict(self.row_b)
        return None

    def test_helpers_scope_jobs_and_keys_to_the_token_user(self):
        self.assertTrue(siteapp.assert_s3_key_owned(KEY_A, DOCTOR_A))
        self.assertTrue(siteapp.assert_s3_key_owned(f"transcripts/users/{DOCTOR_A}/a.json", DOCTOR_A))
        self.assertFalse(siteapp.assert_s3_key_owned(KEY_B, DOCTOR_A))
        self.assertFalse(siteapp.assert_s3_key_owned(f"raw-audio/users/anonymous/x.webm", DOCTOR_A))
        with siteapp.app.app_context(), \
             patch.object(siteapp, "_get_owned_job_row", side_effect=self._owned_only_b):
            row, err = siteapp.get_owned_job_or_404(JOB_B, DOCTOR_A)
            self.assertIsNone(row)
            self.assertEqual(err[1], 404)
            row, err = siteapp.get_owned_job_or_404(JOB_B, DOCTOR_B)
            self.assertIsNone(err)
            self.assertEqual(row["user_id"], DOCTOR_B)

    def test_doctor_a_and_guest_cannot_touch_doctor_b_medical_job(self):
        attacks = [
            ("GET", f"/api/check_status/{JOB_B}", None),
            ("GET", f"/api/trigger_status?job_id={JOB_B}", None),
            ("POST", "/api/retry_trigger", {"jobId": JOB_B}),
            ("POST", "/api/trigger_processing", {
                "jobId": JOB_B, "s3Key": KEY_B, "isMedical": True, "userId": DOCTOR_B,
            }),
            ("POST", "/api/medical/client/v1/record_visit", {
                "jobId": JOB_B, "s3Key": KEY_B, "durationSec": 12,
            }),
            ("POST", "/api/medical/complete_stream_transcription", {
                "jobId": JOB_B, "s3Key": KEY_B, "transcript": "secret-note",
            }),
            ("POST", "/api/medical/client/v1/finalize", {
                "jobId": JOB_B, "s3Key": KEY_B, "transcript": "secret-note",
            }),
        ]
        with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._b_row), \
             patch.object(siteapp, "_get_owned_job_row", side_effect=self._owned_only_b), \
             patch.object(siteapp, "_enforce_medical_request_entitlement", return_value=(True, DOCTOR_A, None)), \
             patch.object(siteapp, "_medical_client_require_access", return_value=(DOCTOR_A, None)), \
             self._as_doctor(DOCTOR_A):
            for method, path, body in attacks:
                with self.subTest(actor="A", path=path):
                    response = self.client.open(path, method=method, json=body)
                    _assert_denied(self, response, allowed=(401, 404))

        with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._b_row), \
             patch.object(siteapp, "_get_owned_job_row", side_effect=self._owned_only_b):
            for method, path, body in attacks:
                with self.subTest(actor="anon", path=path):
                    response = self.client.open(path, method=method, json=body)
                    _assert_denied(self, response, allowed=(401, 404))

    def test_join_and_connect_refuse_foreign_medical_job(self):
        with siteapp.app.app_context(), \
             patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._b_row):
            with self._as_doctor(DOCTOR_A):
                denied = siteapp._job_owner_denied(JOB_B, bearer_token="token-a")
            self.assertIsNotNone(denied)
            self.assertEqual(denied[1], 404)
            with siteapp.app.test_request_context():
                denied = siteapp._job_owner_denied(JOB_B)
            self.assertEqual(denied[1], 401)
            with self._as_doctor(DOCTOR_B):
                self.assertIsNone(siteapp._job_owner_denied(JOB_B, bearer_token="token-b"))

    def _clear_this_worker_memory(self):
        """Simulate the other Gunicorn worker: no in-process job cache."""
        siteapp.job_results_cache.pop(JOB_B, None)
        siteapp.pending_job_info.pop(JOB_B, None)
        siteapp._job_row_missing_until.pop(JOB_B, None)
        siteapp._job_result_s3_missing_until.pop(JOB_B, None)

    def test_other_worker_empty_memory_still_404s_doctor_a_from_db_row(self):
        self._clear_this_worker_memory()
        self.assertNotIn(JOB_B, siteapp.job_results_cache)
        self.assertNotIn(JOB_B, siteapp.pending_job_info)
        with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._b_row), \
             patch.object(siteapp, "_medical_stored_job_aal2_denied", return_value=None), \
             self._as_doctor(DOCTOR_A):
            for path in (
                f"/api/check_status/{JOB_B}",
                f"/api/trigger_status?job_id={JOB_B}",
            ):
                with self.subTest(path=path):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 404)
                    _assert_denied(self, response, allowed=(404,))
            with siteapp.app.app_context():
                denied = siteapp._job_owner_denied(JOB_B)
            self.assertIsNotNone(denied)
            self.assertEqual(denied[1], 404)

        with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._b_row), \
             self._as_doctor(DOCTOR_B):
            with siteapp.app.app_context():
                self.assertIsNone(siteapp._job_owner_denied(JOB_B))

    def test_db_owner_row_wins_over_stale_worker_memory(self):
        siteapp.job_results_cache[JOB_B]["user_id"] = DOCTOR_A
        siteapp.pending_job_info[JOB_B]["user_id"] = DOCTOR_A
        with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._b_row), \
             self._as_doctor(DOCTOR_A):
            with siteapp.app.app_context():
                denied = siteapp._job_owner_denied(JOB_B)
            self.assertIsNotNone(denied)
            self.assertEqual(denied[1], 404)
            response = self.client.get(f"/api/check_status/{JOB_B}")
            self.assertEqual(response.status_code, 404)
            _assert_denied(self, response, allowed=(404,))

    def test_regular_guest_job_keeps_job_id_access(self):
        guest_job = "job-guest-regular"
        siteapp.job_results_cache[guest_job] = {
            "jobId": guest_job,
            "status": "completed",
            "input_s3_key": GUEST_KEY,
            "user_id": "anonymous",
        }
        try:
            with patch.object(siteapp, "_get_job_row_by_runpod_job_id", return_value=None):
                self.assertIsNone(siteapp._job_owner_denied(guest_job))
                response = self.client.get(f"/api/check_status/{guest_job}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json().get("status"), "completed")
        finally:
            siteapp.job_results_cache.pop(guest_job, None)

    def test_live_sid_is_bound_to_the_starting_doctor(self):
        aws_transcribe_stream._SOCKETIO_BRIDGES["sid-b"] = object()
        aws_transcribe_stream._bind_live_session("sid-b", DOCTOR_B)
        aws_transcribe_stream._SOCKETIO_BRIDGES["sid-guest"] = object()

        with self._as_doctor(DOCTOR_A):
            stolen = self.client.post(
                "/api/medical_transcribe_audio?sid=sid-b",
                data=b"\x00\x00",
                headers={"Authorization": "Bearer token-a"},
            )
        _assert_denied(self, stolen)

        guest = self.client.post("/api/medical_transcribe_audio?sid=sid-b", data=b"\x00\x00")
        _assert_denied(self, guest)

        unbound = self.client.post(
            "/api/medical_transcribe_audio?sid=sid-guest",
            data=b"\x00\x00",
            headers={"Authorization": "Bearer token-a"},
        )
        _assert_denied(self, unbound)

        active = self.client.get("/api/transcribe_stream_active")
        self.assertEqual(active.status_code, 404)

    def test_medical_guest_try_is_rejected(self):
        with patch(
            "medical_saas.medical_entitlement_for_access_token",
            return_value=(False, None, "medical_auth_required"),
        ):
            socket_client = siteapp.socketio.test_client(siteapp.app)
            socket_client.emit("medical_transcribe_start", {"guest_try": True, "guestTry": True})
            socket_client.disconnect()
        self.assertFalse(aws_transcribe_stream._SOCKETIO_SESSION_OWNERS)
        self.assertFalse(aws_transcribe_stream._SOCKETIO_BRIDGES)

    def test_callbacks_fail_closed_without_worker_secret(self):
        for path in (
            "/api/burn_subtitles_callback",
            "/api/audio_preprocess_callback",
            "/api/vocal_separation_callback",
        ):
            denied = self.client.post(path, json={"job_id": JOB_B, "task_id": "t1"})
            self.assertEqual(denied.status_code, 401, path)
            wrong = self.client.post(path + "?token=nope", json={"job_id": JOB_B, "task_id": "t1"})
            self.assertEqual(wrong.status_code, 401, path)

        os.environ["GPU_CALLBACK_SECRET"] = "changeme"
        closed = self.client.post(
            "/api/audio_preprocess_callback?token=changeme",
            json={"job_id": JOB_B, "status": "completed"},
        )
        self.assertEqual(closed.status_code, 401)

    def test_valid_doctor_record_visit_still_works(self):
        with patch.object(siteapp, "_medical_client_require_access", return_value=(DOCTOR_A, None)), \
             patch.object(siteapp, "_get_job_row_by_runpod_job_id", return_value=None), \
             patch.object(siteapp, "_get_owned_job_row", return_value=None), \
             patch.object(siteapp, "_jobs_auth_identity", return_value=("Doc", "doc@example.test")), \
             patch.object(siteapp, "_jobs_ensure_medical_row", return_value="row-a") as ensure, \
             patch.object(siteapp, "_record_completed_medical_usage"):
            response = self.client.post(
                "/api/medical/client/v1/record_visit",
                json={"jobId": "job-a", "s3Key": KEY_A, "durationSec": 0},
                headers={"Authorization": "Bearer token-a"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("jobId"), "job-a")
        ensure.assert_called_once()

    def test_valid_doctor_finalize_still_works(self):
        with siteapp.app.app_context():
            completed = siteapp.jsonify({"status": "completed", "engine": "aws_transcribe_stream"})
        formatted = {
            "clean_transcript": "ok",
            "overview": "",
            "key_points": [],
            "action_items": [],
        }
        with patch.object(siteapp, "_medical_client_require_access", return_value=(DOCTOR_A, None)), \
             patch.object(siteapp, "_get_job_row_by_runpod_job_id", return_value=None), \
             patch.object(siteapp, "_get_owned_job_row", return_value=None), \
             patch.object(
                 siteapp,
                 "api_medical_complete_stream_transcription",
                 return_value=(completed, 200),
             ), \
             patch.object(siteapp, "process_medical_transcript", return_value=formatted):
            response = self.client.post(
                "/api/medical/client/v1/finalize",
                json={
                    "jobId": "job-a",
                    "s3Key": KEY_A,
                    "transcript": "synthetic visit text for finalize",
                },
                headers={"Authorization": "Bearer token-a"},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload.get("transcriptionFinalized"))
        self.assertEqual(payload.get("jobId"), "job-a")

    def test_valid_doctor_history_route_still_requires_owner_helper(self):
        with self._as_doctor(DOCTOR_A), \
             patch.object(siteapp, "_require_medical_doctor_aal2_or_error", return_value=(DOCTOR_A, None)), \
             patch.object(siteapp, "_get_owned_job_row", return_value=None):
            response = self.client.get("/api/medical/patient-history/row-b")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("secret-note", response.get_data(as_text=True))

    def test_regular_guest_presign_still_allowed(self):
        with siteapp.app.app_context():
            owner, err = siteapp._authorize_s3_read(GUEST_KEY)
        self.assertEqual(owner, "anonymous")
        self.assertIsNone(err)

    def test_doctor_a_cannot_presign_doctor_b_key(self):
        with self._as_doctor(DOCTOR_A):
            response = self.client.post(
                "/api/get_presigned_url",
                json={"s3Key": KEY_B, "userId": DOCTOR_B},
            )
        _assert_denied(self, response, allowed=(401, 403, 404))


if __name__ == "__main__":
    unittest.main()
