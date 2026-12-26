"""Old-client grace period for live audio POSTs.

Never prints patient names, patient IDs, or transcript text.
"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import aws_transcribe_stream
import siteapp


DOCTOR_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
DOCTOR_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
SID_B = "sid-grace-b"


class _FakeBridge:
    def __init__(self):
        self.chunks = 0

    def handle_audio(self, chunk):
        self.chunks += 1

    def latest_audio_ack(self):
        return {"ok": True}


class MedicalLiveAudioGraceTests(unittest.TestCase):
    def setUp(self):
        self.client = siteapp.app.test_client()
        self._sim = siteapp.SIMULATION_MODE
        siteapp.SIMULATION_MODE = False
        self.bridge = _FakeBridge()
        aws_transcribe_stream._SOCKETIO_BRIDGES[SID_B] = self.bridge
        aws_transcribe_stream._bind_live_session(SID_B, DOCTOR_B)
        aws_transcribe_stream.reset_tokenless_audio_post_count_for_tests()

    def tearDown(self):
        siteapp.SIMULATION_MODE = self._sim
        aws_transcribe_stream._SOCKETIO_BRIDGES.pop(SID_B, None)
        aws_transcribe_stream._SOCKETIO_SESSION_OWNERS.pop(SID_B, None)
        aws_transcribe_stream.reset_tokenless_audio_post_count_for_tests()

    def _post(self, headers=None):
        return self.client.post(
            f"/api/medical_transcribe_audio?sid={SID_B}",
            data=b"\x00\x00",
            headers=headers or {},
        )

    def test_grace_default_allows_tokenless_post_and_counts_it(self):
        with patch.dict(os.environ, {"MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH": ""}, clear=False):
            os.environ.pop("MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH", None)
            with self.assertLogs("aws_transcribe_stream", level="WARNING") as captured:
                response = self._post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.bridge.chunks, 1)
        self.assertEqual(aws_transcribe_stream.tokenless_audio_post_count(), 1)
        joined = "\n".join(captured.output)
        self.assertIn("tokenless_count=1", joined)
        self.assertIn("enforce=False", joined)
        self.assertNotIn("visit.webm", joined)

    def test_grace_still_rejects_another_doctors_token(self):
        with patch.dict(os.environ, {"MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH": "false"}, clear=False), \
             patch.object(siteapp, "_supabase_user_id_from_request", return_value=DOCTOR_A):
            response = self._post(headers={"Authorization": "Bearer token-a"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.bridge.chunks, 0)
        self.assertEqual(aws_transcribe_stream.tokenless_audio_post_count(), 0)

    def test_enforcement_rejects_tokenless_post_after_counting(self):
        with patch.dict(os.environ, {"MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH": "true"}, clear=False):
            with self.assertLogs("aws_transcribe_stream", level="WARNING") as captured:
                response = self._post()
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.bridge.chunks, 0)
        self.assertEqual(aws_transcribe_stream.tokenless_audio_post_count(), 1)
        self.assertIn("enforce=True", "\n".join(captured.output))

    def test_matching_doctor_token_is_accepted_when_enforced(self):
        with patch.dict(os.environ, {"MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH": "true"}, clear=False), \
             patch.object(siteapp, "_supabase_user_id_from_request", return_value=DOCTOR_B):
            response = self._post(headers={"Authorization": "Bearer token-b"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.bridge.chunks, 1)
        self.assertEqual(aws_transcribe_stream.tokenless_audio_post_count(), 0)


if __name__ == "__main__":
    unittest.main()
