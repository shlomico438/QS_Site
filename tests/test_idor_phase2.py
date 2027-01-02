"""Phase 2 IDOR checks for remaining regular-product routes.

Fake ids only. Never prints patient names, patient IDs, or transcript text.
Do not point this file at production.
"""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

import siteapp


USER_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
KEY_A = f"users/{USER_A}/input/clip.mp4"
KEY_B = f"users/{USER_B}/input/clip.mp4"
GUEST_KEY = "users/anonymous/input/guest.mp4"
MEDICAL_KEY_B = f"raw-audio/users/{USER_B}/visit.webm"
JOB_A = "job-user-a"
JOB_B = "job-user-b"
JOB_GUEST = "job-guest"
TASK_B = "task-user-b"
TASK_GUEST = "task-guest"
FORBIDDEN_MARKERS = ("patient", "secret-note")


def _assert_no_leak(test, response):
    body = response.get_data(as_text=True).lower()
    for marker in FORBIDDEN_MARKERS:
        test.assertNotIn(marker, body)
    payload = response.get_json(silent=True) or {}
    test.assertNotIn("output_url", payload)


class IdorPhase2Tests(unittest.TestCase):
    def setUp(self):
        self.client = siteapp.app.test_client()
        self._sim = siteapp.SIMULATION_MODE
        siteapp.SIMULATION_MODE = True
        self._tasks = dict(siteapp.burn_tasks)
        siteapp.burn_tasks.clear()
        self.enterContext(patch.dict(os.environ, {
            "DISABLE_GPT": "1",
            "S3_BUCKET": "qs-regular-standard",
            "MEDICAL_S3_BUCKET": "qs-medical-docs",
            "MEDICAL_AUDIO_S3_BUCKET": "qs-medical-audio",
        }))
        self.enterContext(patch.object(siteapp, "_persist_burn_task_s3"))
        self.enterContext(patch.object(siteapp, "_load_burn_task_s3", return_value={}))
        self.enterContext(patch.object(siteapp, "_burn_input_size_bytes", return_value=12))
        self.enterContext(patch.object(siteapp, "_burn_engine", return_value="local"))
        self.enterContext(patch.object(siteapp, "_burn_allow_local_fallback", return_value=True))
        self.enterContext(patch.object(siteapp, "_burn_on_koyeb", return_value=True))
        self.enterContext(patch.object(siteapp, "_queue_burn_task_on_koyeb"))
        self.enterContext(patch.object(siteapp, "_queue_burn_task_on_ecs", side_effect=RuntimeError("no ecs")))
        self.enterContext(patch.object(siteapp, "_queue_burn_task_on_runpod", side_effect=RuntimeError("no runpod")))
        self.enterContext(patch.object(siteapp, "_queue_burn_task_on_lambda", side_effect=RuntimeError("no lambda")))

    def tearDown(self):
        siteapp.SIMULATION_MODE = self._sim
        siteapp.burn_tasks.clear()
        siteapp.burn_tasks.update(self._tasks)

    def _as_user(self, user_id):
        return patch.object(siteapp, "_supabase_user_id_from_request", return_value=user_id)

    def _job_row(self, job_id, select=None, timeout=None):
        if str(job_id) == JOB_B:
            return {"id": "row-b", "user_id": USER_B, "input_s3_key": KEY_B, "status": "processed", "metadata": {}}
        if str(job_id) == JOB_A:
            return {"id": "row-a", "user_id": USER_A, "input_s3_key": KEY_A, "status": "processed", "metadata": {}}
        if str(job_id) == JOB_GUEST:
            return {
                "id": "row-guest",
                "user_id": "anonymous",
                "input_s3_key": GUEST_KEY,
                "status": "processed",
                "metadata": {},
            }
        return None

    def _burn_body(self, key, user_id):
        return {
            "input_s3_key": key,
            "segments": [{"start": 0, "end": 1, "text": "sample"}],
            "userId": user_id,
        }

    def test_foreign_and_unsigned_cannot_burn_or_read_user_b(self):
        siteapp.burn_tasks[TASK_B] = {
            "status": "completed",
            "user_id": USER_B,
            "input_s3_key": KEY_B,
            "output_s3_key": f"users/{USER_B}/output/movie.mp4",
            "bucket": "qs-regular-standard",
        }
        storage = MagicMock()
        storage.generate_presigned_url.return_value = "https://example.test/b-movie"
        with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._job_row), \
             patch.object(siteapp, "_s3_boto_client", return_value=storage), \
             patch.object(siteapp, "_update_job_timings") as timings:
            with self._as_user(USER_A):
                burn = self.client.post("/api/burn_subtitles_server", json=self._burn_body(KEY_B, USER_B))
                status = self.client.get(f"/api/burn_subtitles_status?task_id={TASK_B}")
                fmt = self.client.post("/api/format_transcript_summary", json={
                    "text": "sample",
                    "userId": USER_B,
                    "jobId": JOB_B,
                })
            unsigned_burn = self.client.post("/api/burn_subtitles_server", json=self._burn_body(KEY_B, USER_B))
            unsigned_status = self.client.get(f"/api/burn_subtitles_status?task_id={TASK_B}")
            unsigned_fmt = self.client.post("/api/format_transcript_summary", json={
                "text": "sample",
                "userId": USER_B,
                "jobId": JOB_B,
            })
        self.assertEqual(burn.status_code, 404)
        self.assertEqual(status.status_code, 404)
        self.assertEqual(fmt.status_code, 404)
        self.assertEqual(unsigned_burn.status_code, 404)
        self.assertEqual(unsigned_status.status_code, 404)
        self.assertEqual(unsigned_fmt.status_code, 200)
        for response in (burn, status, fmt, unsigned_burn, unsigned_status):
            _assert_no_leak(self, response)
        storage.generate_presigned_url.assert_not_called()
        for call in timings.call_args_list:
            self.assertNotEqual(call.kwargs.get("user_id"), USER_B)
            if call.args:
                self.assertNotEqual(call.args[0], JOB_B)

    def test_signed_in_user_can_burn_and_poll_own_task(self):
        with self._as_user(USER_A):
            started = self.client.post("/api/burn_subtitles_server", json=self._burn_body(KEY_A, USER_B))
            self.assertEqual(started.status_code, 202)
            task_id = started.get_json()["task_id"]
            self.assertEqual(siteapp.burn_tasks[task_id]["user_id"], USER_A)
            siteapp.burn_tasks[task_id].update({
                "status": "completed",
                "output_s3_key": f"users/{USER_A}/output/movie.mp4",
            })
            storage = MagicMock()
            storage.generate_presigned_url.return_value = "https://example.test/a-movie"
            with patch.object(siteapp, "_s3_boto_client", return_value=storage):
                status = self.client.get(f"/api/burn_subtitles_status?task_id={task_id}")
        self.assertEqual(status.status_code, 200)
        payload = status.get_json()
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["output_url"], "https://example.test/a-movie")

    def test_signed_in_burn_maps_stale_anonymous_key_after_claim(self):
        claimed = f"users/{USER_A}/input/guest.mp4"
        with self._as_user(USER_A), patch.object(
            siteapp, "_s3_object_exists", side_effect=lambda bucket, key: key == claimed
        ):
            started = self.client.post(
                "/api/burn_subtitles_server",
                json=self._burn_body(GUEST_KEY, USER_A),
            )
        self.assertEqual(started.status_code, 202)
        task_id = started.get_json()["task_id"]
        self.assertEqual(siteapp.burn_tasks[task_id]["user_id"], USER_A)
        self.assertEqual(siteapp.burn_tasks[task_id]["input_s3_key"], claimed)

    def test_signed_in_cannot_burn_unclaimed_anonymous_key(self):
        with self._as_user(USER_A), patch.object(siteapp, "_s3_object_exists", return_value=False):
            denied = self.client.post(
                "/api/burn_subtitles_server",
                json=self._burn_body(GUEST_KEY, USER_A),
            )
        self.assertEqual(denied.status_code, 404)
        _assert_no_leak(self, denied)

    def test_guest_burn_and_status_still_work_for_anonymous_keys(self):
        started = self.client.post("/api/burn_subtitles_server", json=self._burn_body(GUEST_KEY, "anonymous"))
        self.assertEqual(started.status_code, 202)
        task_id = started.get_json()["task_id"]
        self.assertEqual(siteapp.burn_tasks[task_id]["user_id"], "anonymous")
        status = self.client.get(f"/api/burn_subtitles_status?task_id={task_id}")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.get_json()["status"], "processing")

    def test_guest_cannot_burn_medical_or_signed_in_keys(self):
        medical = self.client.post("/api/burn_subtitles_server", json=self._burn_body(MEDICAL_KEY_B, USER_B))
        signed = self.client.post("/api/burn_subtitles_server", json=self._burn_body(KEY_A, USER_A))
        self.assertEqual(medical.status_code, 404)
        self.assertEqual(signed.status_code, 404)
        _assert_no_leak(self, medical)
        _assert_no_leak(self, signed)

    def test_guest_format_still_returns_submitted_text(self):
        with patch.object(siteapp, "_get_last_callback_for_gpt", return_value=(None, None, None)), \
             patch.object(siteapp, "_update_job_timings") as timings:
            response = self.client.post("/api/format_transcript_summary", json={
                "text": "sample",
                "userId": "anonymous",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["clean_transcript"], "sample")
        timings.assert_not_called()

    def test_signed_in_format_uses_token_user_for_own_job(self):
        with self._as_user(USER_A), \
             patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._job_row), \
             patch.object(siteapp, "_update_job_timings") as timings:
            response = self.client.post("/api/format_transcript_summary", json={
                "text": "sample",
                "userId": USER_B,
                "jobId": JOB_A,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["clean_transcript"], "sample")
        timings.assert_called()
        self.assertEqual(timings.call_args.kwargs.get("user_id"), USER_A)

    def test_medical_summary_path_still_uses_token_user(self):
        formatted = {
            "clean_transcript": "sample",
            "medical_chief_complaint": "sample",
        }
        with patch.dict(os.environ, {"DISABLE_GPT": "0", "GPT_DISABLED": "0"}), \
             patch.object(siteapp, "_supabase_user_id_from_request", return_value=USER_A), \
             patch("medical_saas.require_medical_entitlement", return_value=(USER_A, {"subscription_plan": "professional"}, None)), \
             patch("medical_saas.medical_web_clinical_denied", return_value=None), \
             patch.object(siteapp, "process_medical_transcript", return_value=formatted) as shared:
            response = self.client.post(
                "/api/format_transcript_summary",
                json={
                    "isMedical": True,
                    "mode": "summary",
                    "text": "sample medical text for format that is long enough to summarize",
                    "userId": USER_B,
                },
                headers={"Authorization": "Bearer token"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(shared.call_args.kwargs.get("user_id"), USER_A)

    def test_feedback_does_not_store_a_body_user_id(self):
        stored_ids = []

        def _persist(**kwargs):
            stored_ids.append(kwargs.get("user_id"))
            return True

        with patch.object(siteapp, "_persist_user_feedback", side_effect=_persist), \
             patch.object(siteapp, "_send_email_via_zoho", return_value=True):
            forged = self.client.post("/api/registration-feedback", json={
                "email": "guest@example.test",
                "like": "ok",
                "userId": USER_B,
                "source": "post_export",
            })
            with self._as_user(USER_A):
                own = self.client.post("/api/registration-feedback", json={
                    "email": "a@example.test",
                    "like": "ok",
                    "userId": USER_B,
                    "source": "post_export",
                })
        self.assertEqual(forged.status_code, 200)
        self.assertEqual(own.status_code, 200)
        self.assertEqual(stored_ids, [None, USER_A])
        self.assertNotIn(USER_B, stored_ids)

    def test_unsigned_feedback_does_not_keep_body_user_id(self):
        captured = {}

        def _persist(**kwargs):
            captured.update(kwargs)
            return True

        with patch.object(siteapp, "_persist_user_feedback", side_effect=_persist), \
             patch.object(siteapp, "_send_email_via_zoho", return_value=True):
            response = self.client.post("/api/registration-feedback", json={
                "email": "guest@example.test",
                "like": "ok",
                "userId": USER_B,
            })
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(captured.get("user_id"))
        self.assertNotEqual(captured.get("user_id"), USER_B)

    def _translate_body(self, job_id=None):
        body = {"segments": [{"start": 0, "end": 1, "text": "sample"}], "targetLang": "he"}
        if job_id:
            body["jobId"] = job_id
        return body

    def test_user_a_cannot_update_user_b_timings_through_translate(self):
        last_callback = (JOB_B, 1.0, USER_B)
        with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._job_row), \
             patch.object(siteapp, "_get_last_callback_for_gpt", return_value=last_callback), \
             patch.object(siteapp, "_update_job_timings") as timings:
            with self._as_user(USER_A):
                foreign = self.client.post("/api/translate_segments", json=self._translate_body(JOB_B))
                omitted = self.client.post("/api/translate_segments", json=self._translate_body())
            unsigned_foreign = self.client.post("/api/translate_segments", json=self._translate_body(JOB_B))
            unsigned_omitted = self.client.post("/api/translate_segments", json=self._translate_body())
        self.assertEqual(foreign.status_code, 404)
        self.assertEqual(unsigned_foreign.status_code, 404)
        self.assertEqual(omitted.status_code, 200)
        self.assertEqual(unsigned_omitted.status_code, 200)
        self.assertEqual(omitted.get_json()["segments"][0]["text"], "sample")
        _assert_no_leak(self, foreign)
        _assert_no_leak(self, unsigned_foreign)
        for call in timings.call_args_list:
            self.assertNotEqual(call.kwargs.get("user_id"), USER_B)
            if call.args:
                self.assertNotEqual(call.args[0], JOB_B)
        timings.assert_not_called()

    def test_signed_in_translate_updates_own_job(self):
        with self._as_user(USER_A), \
             patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._job_row), \
             patch.object(siteapp, "_update_job_timings") as timings:
            response = self.client.post("/api/translate_segments", json=self._translate_body(JOB_A))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["segments"][0]["text"], "sample")
        timings.assert_called()
        self.assertEqual(timings.call_args.args[0], JOB_A)
        self.assertEqual(timings.call_args.kwargs.get("user_id"), USER_A)

    def test_guest_translate_still_works(self):
        with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._job_row), \
             patch.object(siteapp, "_update_job_timings") as timings:
            omitted = self.client.post("/api/translate_segments", json=self._translate_body())
            own = self.client.post("/api/translate_segments", json=self._translate_body(JOB_GUEST))
        self.assertEqual(omitted.status_code, 200)
        self.assertEqual(own.status_code, 200)
        self.assertEqual(omitted.get_json()["segments"][0]["text"], "sample")
        self.assertEqual(own.get_json()["segments"][0]["text"], "sample")
        timings.assert_called()
        self.assertEqual(timings.call_args.args[0], JOB_GUEST)
        self.assertEqual(timings.call_args.kwargs.get("user_id"), "anonymous")

    def test_music_context_ignores_a_foreign_job_id(self):
        siteapp.pending_job_info[JOB_B] = {
            "user_id": USER_B,
            "transcription_options": {"audio_profile": "music"},
        }
        siteapp.pending_job_info[JOB_A] = {
            "user_id": USER_A,
            "transcription_options": {"audio_profile": "music"},
        }
        siteapp.pending_job_info[JOB_GUEST] = {
            "user_id": "anonymous",
            "transcription_options": {"audio_profile": "music"},
        }
        try:
            with patch.object(siteapp, "_get_job_row_by_runpod_job_id", side_effect=self._job_row), \
                 patch.object(siteapp, "_load_vocal_separation_handoff", return_value={}):
                with siteapp.app.test_request_context():
                    with self._as_user(USER_A):
                        self.assertFalse(siteapp._format_request_is_music_context({}, JOB_B, check_owner=True))
                        self.assertTrue(siteapp._format_request_is_music_context({}, JOB_A, check_owner=True))
                    self.assertFalse(siteapp._format_request_is_music_context({}, JOB_B, check_owner=True))
                    self.assertTrue(siteapp._format_request_is_music_context({}, JOB_GUEST, check_owner=True))
                with self._as_user(USER_A):
                    foreign_fmt = self.client.post("/api/format_transcript_summary", json={
                        "text": "sample",
                        "jobId": JOB_B,
                    })
        finally:
            siteapp.pending_job_info.pop(JOB_A, None)
            siteapp.pending_job_info.pop(JOB_B, None)
            siteapp.pending_job_info.pop(JOB_GUEST, None)
        self.assertEqual(foreign_fmt.status_code, 404)


if __name__ == "__main__":
    unittest.main()
