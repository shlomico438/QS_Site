"""Soniox gap text and the missing-key failure. No network."""

import os
import unittest
import wave
from io import BytesIO

import soniox_transcribe as sx
from soniox_stream import _join_tokens


class SonioxGapTests(unittest.TestCase):
    def test_one_gap_uses_the_full_file_text(self):
        gaps = [{'id': 'full', 'startMs': 0, 'endMs': 10000, 'placeholder': '[[gap]]'}]
        out = sx.fill_gap_transcript('[[gap]]', gaps, 'המטופל בן 54', [])
        self.assertEqual(out, 'המטופל בן 54')

    def test_several_gaps_follow_token_times(self):
        tokens = [
            {'text': 'ימין ', 'start_ms': 1000},
            {'text': '39', 'start_ms': 1400},
            {'text': ' שמאל ', 'start_ms': 5000},
            {'text': '36', 'start_ms': 5400},
        ]
        gaps = [
            {'id': 'a', 'startMs': 0, 'endMs': 3000, 'placeholder': '{a}'},
            {'id': 'b', 'startMs': 3000, 'endMs': 8000, 'placeholder': '{b}'},
        ]
        out = sx.fill_gap_transcript('קצב {a} מול {b}', gaps, 'ignored', tokens)
        self.assertEqual(out, 'קצב ימין 39 מול שמאל 36')

    def test_pcm_becomes_a_wav(self):
        wav = sx.pcm16_to_wav(b'\x00\x00' * 160)
        with wave.open(BytesIO(wav), 'rb') as handle:
            self.assertEqual(handle.getnchannels(), 1)
            self.assertEqual(handle.getframerate(), 16000)
            self.assertEqual(handle.getnframes(), 160)

    def test_missing_key_is_a_visible_error(self):
        old = os.environ.pop('SONIOX_API_KEY', None)
        try:
            with self.assertRaises(sx.SonioxError) as caught:
                sx.transcribe_bytes(b'not-audio', filename='visit.wav')
            self.assertEqual(caught.exception.code, 'soniox_not_configured')
        finally:
            if old is not None:
                os.environ['SONIOX_API_KEY'] = old

    def test_final_tokens_append_and_live_tail_is_replaced(self):
        final, live = _join_tokens([
            {'text': 'שלום ', 'is_final': True},
            {'text': 'דוק', 'is_final': False},
        ])
        self.assertEqual(final, 'שלום ')
        self.assertEqual(live, 'דוק')

    def test_end_marker_is_not_spoken_text(self):
        final, live = _join_tokens([
            {'text': 'בסדר.', 'is_final': True},
            {'text': '<end>', 'is_final': True},
            {'text': 'אוקיי', 'is_final': False},
        ])
        self.assertEqual(final, 'בסדר.')
        self.assertEqual(live, 'אוקיי')
        self.assertEqual(sx.spoken_text('הכול טוב.<end>'), 'הכול טוב.')


if __name__ == '__main__':
    unittest.main()
