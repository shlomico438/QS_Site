"""Phase 1.5 storage isolation: regular routes must not reach medical buckets.

Fake ids and keys only. Never prints patient names, patient IDs, or transcript text.
"""

from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

import siteapp


USER_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
DOCTOR_A = "dddddddd-dddd-dddd-dddd-dddddddddddd"
REGULAR_KEY_A = f"users/{USER_A}/input/clip.mp4"
REGULAR_KEY_B = f"users/{USER_B}/input/clip.mp4"
GUEST_KEY = "users/anonymous/input/guest.mp4"
MEDICAL_KEY_A = f"raw-audio/users/{DOCTOR_A}/visit.webm"
MEDICAL_KEY_B = f"raw-audio/users/{USER_B}/visit.webm"
STANDARD_BUCKET = "qs-regular-standard"
MEDICAL_DOCS_BUCKET = "qs-medical-docs"
MEDICAL_AUDIO_BUCKET = "qs-medical-audio"
FORBIDDEN_MARKERS = ("patient", "secret-note")


def _assert_no_fixture_leak(test, response):
    body = response.get_data(as_text=True).lower()
    for marker in FORBIDDEN_MARKERS:
        test.assertNotIn(marker, body)


class StorageIsolationPhase15Tests(unittest.TestCase):
    def setUp(self):
        self.client = siteapp.app.test_client()
        self._sim = siteapp.SIMULATION_MODE
        siteapp.SIMULATION_MODE = True
        self.enterContext(patch.dict(os.environ, {
            "S3_BUCKET": STANDARD_BUCKET,
            "MEDICAL_S3_BUCKET": MEDICAL_DOCS_BUCKET,
            "MEDICAL_AUDIO_S3_BUCKET": MEDICAL_AUDIO_BUCKET,
            "MEDICAL_S3_LEGACY_BUCKET": "none",
            "S3_ENDPOINT_URL": "",
            "R2_ENDPOINT_URL": "",
            "R2_ACCESS_KEY_ID": "",
            "R2_SECRET_ACCESS_KEY": "",
        }))

    def tearDown(self):
        siteapp.SIMULATION_MODE = self._sim

    def _as_user(self, user_id):
        return patch.object(siteapp, "_supabase_user_id_from_request", return_value=user_id)

    def test_presign_and_exists_ignore_client_ismedical_on_regular_keys(self):
        storage = MagicMock()
        storage.generate_presigned_url.return_value = "https://example.test/regular"
        storage.head_object.return_value = {"ContentLength": 12}
        with self._as_user(USER_A), \
             patch.object(siteapp, "_s3_boto_client", return_value=storage), \
             patch.object(siteapp, "_s3_object_stat", return_value="missing"):
            presign = self.client.post("/api/get_presigned_url", json={
                "s3Key": REGULAR_KEY_A,
                "userId": USER_A,
                "isMedical": True,
                "forcePresigned": True,
            })
            exists = self.client.post("/api/s3_exists", json={
                "s3Key": REGULAR_KEY_A,
                "userId": USER_A,
                "isMedical": True,
            })
        self.assertEqual(presign.status_code, 200)
        self.assertEqual(exists.status_code, 200)
        buckets = []
        for call in storage.generate_presigned_url.call_args_list:
            buckets.append((call.kwargs.get("Params") or {}).get("Bucket"))
        for call in storage.head_object.call_args_list:
            buckets.append(call.kwargs.get("Bucket"))
        self.assertTrue(buckets)
        for bucket in buckets:
            self.assertEqual(bucket, STANDARD_BUCKET)
            self.assertNotIn(bucket, (MEDICAL_DOCS_BUCKET, MEDICAL_AUDIO_BUCKET))
        helper_bucket = siteapp._presign_bucket_for_key(
            USER_A, REGULAR_KEY_A, {"isMedical": True, "is_medical": True},
        )
        self.assertEqual(helper_bucket, STANDARD_BUCKET)
        download_bucket = siteapp._presign_bucket_for_key(
            "", "download/installer.exe", {"isMedical": True},
        )
        self.assertEqual(download_bucket, STANDARD_BUCKET)

    def test_regular_guest_presign_still_uses_standard_bucket(self):
        storage = MagicMock()
        storage.generate_presigned_url.return_value = "https://example.test/guest"
        with patch.object(siteapp, "_s3_boto_client", return_value=storage):
            response = self.client.post("/api/get_presigned_url", json={
                "s3Key": GUEST_KEY,
                "userId": "anonymous",
                "forcePresigned": True,
            })
        self.assertEqual(response.status_code, 200)
        params = storage.generate_presigned_url.call_args.kwargs.get("Params") or {}
        self.assertEqual(params.get("Bucket"), STANDARD_BUCKET)
        self.assertEqual(params.get("Key"), GUEST_KEY)

    def test_doctor_presign_still_uses_medical_bucket_for_medical_key(self):
        storage = MagicMock()
        with self._as_user(DOCTOR_A), \
             patch.object(siteapp, "_medical_stored_s3_aal2_denied", return_value=None), \
             patch.object(siteapp, "_s3_object_stat", return_value="exists"), \
             patch.object(siteapp, "_s3_boto_client", return_value=storage):
            response = self.client.post("/api/get_presigned_url", json={
                "s3Key": MEDICAL_KEY_A,
                "userId": DOCTOR_A,
                "isMedical": True,
            })
        self.assertEqual(response.status_code, 200)
        payload = response.get_json() or {}
        self.assertEqual(payload.get("via"), "app_proxy")
        self.assertTrue(str(payload.get("url") or "").startswith("/api/stream_s3_media/"))
        storage.generate_presigned_url.assert_not_called()
        self.assertEqual(
            siteapp._presign_bucket_for_key(DOCTOR_A, MEDICAL_KEY_A, {"isMedical": False}),
            MEDICAL_AUDIO_BUCKET,
        )

    def test_save_job_result_regular_key_ignores_ismedical(self):
        with self._as_user(USER_A), \
             patch.object(siteapp, "_enforce_medical_request_entitlement", return_value=(True, USER_A, None)), \
             patch.object(siteapp, "_get_transcript_json_from_s3", return_value={}), \
             patch.object(siteapp, "_put_transcript_json_to_s3", return_value="users/a/output/clip.json") as put:
            response = self.client.post("/api/save_job_result", json={
                "userId": USER_A,
                "input_s3_key": REGULAR_KEY_A,
                "isMedical": True,
                "segments": [{"text": "ok"}],
            })
        self.assertEqual(response.status_code, 200)
        self.assertFalse((response.get_json() or {}).get("isMedical"))
        self.assertEqual(put.call_args.kwargs.get("is_medical"), False)
        profile = siteapp._resolve_storage_profile(
            USER_A, input_s3_key=REGULAR_KEY_A, is_medical=put.call_args.kwargs.get("is_medical"),
        )
        self.assertEqual(profile["bucket"], STANDARD_BUCKET)
        self.assertFalse(profile["is_medical"])

    def test_save_job_result_guest_and_doctor_still_work(self):
        with patch.object(siteapp, "_get_transcript_json_from_s3", return_value={}), \
             patch.object(siteapp, "_put_transcript_json_to_s3", return_value="out.json") as put:
            guest = self.client.post("/api/save_job_result", json={
                "userId": "anonymous",
                "input_s3_key": GUEST_KEY,
                "segments": [{"text": "guest"}],
            })
            self.assertEqual(guest.status_code, 200)
            self.assertEqual(put.call_args.args[:2], ("anonymous", GUEST_KEY))
            self.assertFalse(put.call_args.kwargs.get("is_medical"))

        with self._as_user(DOCTOR_A), \
             patch.object(siteapp, "_enforce_medical_request_entitlement", return_value=(True, DOCTOR_A, None)), \
             patch.object(siteapp, "_get_transcript_json_from_s3", return_value={}), \
             patch.object(siteapp, "_put_transcript_json_to_s3", return_value="transcripts/a.json") as put:
            doctor = self.client.post("/api/save_job_result", json={
                "userId": DOCTOR_A,
                "input_s3_key": MEDICAL_KEY_A,
                "isMedical": True,
                "segments": [{"text": "ok"}],
            })
        self.assertEqual(doctor.status_code, 200)
        self.assertTrue((doctor.get_json() or {}).get("isMedical"))
        self.assertEqual(put.call_args.kwargs.get("is_medical"), True)

    def test_regular_user_cannot_trigger_medical_key_or_foreign_key(self):
        storage = MagicMock()
        with self._as_user(USER_A), \
             patch.object(siteapp, "_enforce_medical_request_entitlement", return_value=(False, None, None)), \
             patch.object(siteapp, "_s3_boto_client", return_value=storage), \
             patch.object(siteapp, "_resolve_audio_profile_for_job") as profile:
            medical = self.client.post("/api/trigger_processing", json={
                "jobId": "job-regular-a",
                "s3Key": MEDICAL_KEY_B,
                "userId": USER_A,
                "isMedical": False,
            })
            foreign = self.client.post("/api/trigger_processing", json={
                "jobId": "job-regular-a",
                "s3Key": REGULAR_KEY_B,
                "userId": USER_A,
                "isMedical": False,
            })
        self.assertEqual(medical.status_code, 404)
        self.assertEqual(foreign.status_code, 404)
        _assert_no_fixture_leak(self, medical)
        _assert_no_fixture_leak(self, foreign)
        storage.assert_not_called()
        profile.assert_not_called()

    def test_regular_trigger_rejects_mismatched_or_medical_bucket(self):
        storage = MagicMock()
        with self._as_user(USER_A), \
             patch.object(siteapp, "_s3_boto_client", return_value=storage), \
             patch.object(siteapp, "_resolve_audio_profile_for_job") as profile:
            mismatch = self.client.post("/api/trigger_processing", json={
                "jobId": "job-regular-a",
                "s3Key": REGULAR_KEY_A,
                "userId": USER_A,
                "bucket": "some-other-bucket",
                "isMedical": False,
            })
            medical_bucket = self.client.post("/api/trigger_processing", json={
                "jobId": "job-regular-a",
                "s3Key": REGULAR_KEY_A,
                "userId": USER_A,
                "bucket": MEDICAL_AUDIO_BUCKET,
                "isMedical": False,
            })
        self.assertEqual(mismatch.status_code, 400)
        self.assertEqual(medical_bucket.status_code, 400)
        storage.assert_not_called()
        profile.assert_not_called()

    def test_regular_signed_in_and_guest_trigger_still_work(self):
        profile = ({"profile": "speech", "reason": "test"}, "test")
        with patch.object(siteapp, "_resolve_audio_profile_for_job", return_value=profile), \
             patch.object(siteapp, "_s3_boto_client") as storage:
            with self._as_user(USER_A):
                signed = self.client.post("/api/trigger_processing", json={
                    "jobId": "job-regular-a",
                    "s3Key": REGULAR_KEY_A,
                    "userId": USER_A,
                    "bucket": STANDARD_BUCKET,
                    "isMedical": False,
                })
            guest = self.client.post("/api/trigger_processing", json={
                "jobId": "job-guest",
                "s3Key": GUEST_KEY,
                "userId": "anonymous",
                "bucket": STANDARD_BUCKET,
                "isMedical": False,
            })
        self.assertEqual(signed.status_code, 202)
        self.assertEqual(guest.status_code, 202)
        self.assertTrue((signed.get_json() or {}).get("simulation"))
        self.assertTrue((guest.get_json() or {}).get("simulation"))
        storage.assert_not_called()

    def test_doctor_trigger_still_works_on_own_medical_key(self):
        with self._as_user(DOCTOR_A), \
             patch.object(siteapp, "_enforce_medical_request_entitlement", return_value=(True, DOCTOR_A, None)), \
             patch.object(siteapp, "_medical_job_key_denied", return_value=None), \
             patch.object(siteapp, "_require_medical_kms_or_raise", return_value=""), \
             patch.object(siteapp, "_s3_boto_client") as storage:
            response = self.client.post("/api/trigger_processing", json={
                "jobId": "job-doctor-a",
                "s3Key": MEDICAL_KEY_A,
                "userId": DOCTOR_A,
                "bucket": MEDICAL_AUDIO_BUCKET,
                "isMedical": True,
            })
        self.assertEqual(response.status_code, 202)
        self.assertTrue((response.get_json() or {}).get("simulation"))
        storage.assert_not_called()
        self.assertEqual(
            siteapp._trigger_server_bucket(DOCTOR_A, MEDICAL_KEY_A),
            MEDICAL_AUDIO_BUCKET,
        )


if __name__ == "__main__":
    unittest.main()
