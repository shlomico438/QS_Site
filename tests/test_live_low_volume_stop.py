"""Low-volume live-stream cutoff. Never prints audio or transcript text."""

from __future__ import annotations

import os
import struct
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import aws_transcribe_stream
import siteapp


DOCTOR = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
SID = "sid-low-volume"

QUIET_PCM = b"\x00\x00" * 160
SPEECH_PCM = struct.pack("<h", 4000) * 160


class _FakeBridge:
    def __init__(self):
        self.chunks = 0
        self.closed = False
        self.finished = False
        self.sent = []

    def handle_audio(self, chunk):
        self.chunks += 1

    def latest_audio_ack(self):
        return {"ok": True}

    def close(self):
        self.closed = True

    def finish(self, stop_timeout_sec=8.0):
        self.finished = True
        return {"type": "transcript", "transcript": ""}

    def _send(self, payload):
        self.sent.append(payload)


class LiveLowVolumeClockTests(unittest.TestCase):
    def test_quiet_audio_stops_after_the_window(self):
        bridge = SimpleNamespace()
        with patch.dict(os.environ, {"MEDICAL_LIVE_LOW_VOLUME_STOP_SEC": "15"}, clear=False):
            self.assertFalse(aws_transcribe_stream._live_low_volume_should_stop(bridge, QUIET_PCM, now=100.0))
            self.assertFalse(aws_transcribe_stream._live_low_volume_should_stop(bridge, QUIET_PCM, now=114.0))
            self.assertTrue(aws_transcribe_stream._live_low_volume_should_stop(bridge, QUIET_PCM, now=115.0))

    def test_speech_resets_the_clock(self):
        bridge = SimpleNamespace()
        with patch.dict(os.environ, {"MEDICAL_LIVE_LOW_VOLUME_STOP_SEC": "15"}, clear=False):
            self.assertFalse(aws_transcribe_stream._live_low_volume_should_stop(bridge, QUIET_PCM, now=10.0))
            self.assertFalse(aws_transcribe_stream._live_low_volume_should_stop(bridge, SPEECH_PCM, now=20.0))
            self.assertFalse(aws_transcribe_stream._live_low_volume_should_stop(bridge, QUIET_PCM, now=21.0))
            self.assertFalse(aws_transcribe_stream._live_low_volume_should_stop(bridge, QUIET_PCM, now=35.0))
            self.assertTrue(aws_transcribe_stream._live_low_volume_should_stop(bridge, QUIET_PCM, now=36.0))


class LiveLowVolumeHttpTests(unittest.TestCase):
    def setUp(self):
        self.client = siteapp.app.test_client()
        self._sim = siteapp.SIMULATION_MODE
        siteapp.SIMULATION_MODE = False
        self.bridge = _FakeBridge()
        aws_transcribe_stream._SOCKETIO_BRIDGES[SID] = self.bridge
        aws_transcribe_stream._bind_live_session(SID, DOCTOR)

    def tearDown(self):
        siteapp.SIMULATION_MODE = self._sim
        aws_transcribe_stream._SOCKETIO_BRIDGES.pop(SID, None)
        aws_transcribe_stream._SOCKETIO_SESSION_OWNERS.pop(SID, None)

    def _post(self, pcm):
        return self.client.post(
            f"/api/medical_transcribe_audio?sid={SID}",
            data=pcm,
            headers={"Authorization": "Bearer token-b"},
        )

    def test_quiet_post_stops_the_live_bridge_with_http_200(self):
        with patch.dict(os.environ, {
            "MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH": "true",
            "MEDICAL_LIVE_LOW_VOLUME_STOP_SEC": "2",
        }, clear=False), patch.object(siteapp, "_supabase_user_id_from_request", return_value=DOCTOR):
            first = self._post(QUIET_PCM)
            self.assertEqual(first.status_code, 200)
            self.assertIn(SID, aws_transcribe_stream._SOCKETIO_BRIDGES)
            self.bridge._low_volume_since = time.monotonic() - 3
            stopped = self._post(QUIET_PCM)
        self.assertEqual(stopped.status_code, 200)
        body = stopped.get_json()
        self.assertEqual(body.get("type"), "error")
        self.assertEqual(body.get("error"), "low_volume_timeout")
        self.assertNotIn(SID, aws_transcribe_stream._SOCKETIO_BRIDGES)
        self.assertTrue(self.bridge.closed)
        self.assertTrue(self.bridge.finished)
        self.assertEqual(self.bridge.sent[-1].get("error"), "low_volume_timeout")
        later = self._post(QUIET_PCM)
        self.assertEqual(later.status_code, 404)


if __name__ == "__main__":
    unittest.main()
