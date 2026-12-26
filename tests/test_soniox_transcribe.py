"""Soniox gap text and the missing-key failure. No network."""

import os
import socket
import unittest
import wave
from io import BytesIO

import soniox_transcribe as sx
from soniox_stream import SonioxStreamBridge, _is_timeout_exc, _join_tokens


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

    def test_speaker_turns_group_soniox_labels(self):
        tokens = [
            {'text': 'שלום ', 'speaker': '1', 'is_final': True},
            {'text': 'דוקטור.', 'speaker': '1', 'is_final': True},
            {'text': 'בוקר טוב.', 'speaker': '2', 'is_final': True},
            {'text': '<end>', 'speaker': '2', 'is_final': True},
        ]
        turns = sx.soniox_speaker_turns(tokens)
        self.assertEqual([turn['speaker'] for turn in turns], ['SPEAKER_00', 'SPEAKER_01'])
        self.assertEqual(turns[0]['text'], 'שלום דוקטור.')
        self.assertEqual(
            sx.soniox_speaker_transcript(tokens, hebrew=True),
            'דובר 1: שלום דוקטור.\nדובר 2: בוקר טוב.',
        )

    def test_tokens_without_speaker_stay_unlabeled(self):
        self.assertEqual(sx.soniox_speaker_turns([{'text': 'שלום'}]), [])
        self.assertEqual(sx.soniox_speaker_transcript([{'text': 'שלום'}]), '')

    def test_live_partial_keeps_plain_text_and_speaker_lines(self):
        sent = []
        bridge = SonioxStreamBridge(send=sent.append)
        bridge._alive = True
        bridge._on_message(
            '{"tokens":['
            '{"text":"שלום ","speaker":"1","is_final":true},'
            '{"text":"מה שלומך","speaker":"2","is_final":false}'
            ']}'
        )
        partial = [item for item in sent if item.get('type') == 'partial'][-1]
        self.assertEqual(partial['text'], 'שלום מה שלומך')
        self.assertEqual(partial['speaker_text'], 'דובר 1: שלום\nדובר 2: מה שלומך')
        bridge._finished.set()
        finished = bridge.finish()
        self.assertEqual(finished['transcript'], 'שלום מה שלומך')
        self.assertEqual(finished['speaker_transcript'], 'דובר 1: שלום\nדובר 2: מה שלומך')

    def test_resume_keeps_earlier_speaker_lines(self):
        bridge = SonioxStreamBridge(send=lambda _payload: None)
        bridge._alive = True
        bridge._prefix = ''
        bridge._on_message(
            '{"tokens":[{"text":"שלום","speaker":"1","is_final":true}]}'
        )
        bridge._commit_for_resume()
        bridge._on_message(
            '{"tokens":[{"text":"בוקר טוב","speaker":"1","is_final":true}]}'
        )
        self.assertEqual(bridge._full_text().strip(), 'שלוםבוקר טוב')
        self.assertEqual(
            bridge._speaker_text(),
            'דובר 1: שלום\nדובר 1: בוקר טוב',
        )
        self.assertEqual(bridge._on_message('{"error_code":408,"error_message":"Request timeout."}'), 'reconnect')

    def test_recv_timeout_names_are_not_treated_as_disconnects(self):
        self.assertTrue(_is_timeout_exc(TimeoutError('The read operation timed out')))
        self.assertTrue(_is_timeout_exc(socket.timeout('timed out')))
        self.assertFalse(_is_timeout_exc(ConnectionResetError('reset')))

    def test_failed_audio_send_keeps_the_chunk_for_reconnect(self):
        bridge = SonioxStreamBridge(send=lambda _payload: None)

        class Boom:
            def send(self, *_args, **_kwargs):
                raise OSError('closed')

            def close(self):
                return None

        bridge._ready = True
        bridge._ws = Boom()
        bridge.handle_audio(b'\x01\x00')
        self.assertEqual(bytes(bridge._pending), b'\x01\x00')
        self.assertIsNone(bridge._ws)

    def test_restart_keeps_committed_speaker_lines(self):
        from soniox_stream import _committed_prefixes
        plain, speaker = _committed_prefixes('דובר 1: שלום\nדובר 2: מה שלומך')
        self.assertEqual(plain, 'שלום מה שלומך')
        self.assertEqual(speaker, 'דובר 1: שלום\nדובר 2: מה שלומך')
        bridge = SonioxStreamBridge(send=lambda _payload: None)
        bridge._alive = True
        bridge._prefix, bridge._speaker_prefix = _committed_prefixes(speaker)
        bridge._on_message(
            '{"tokens":[{"text":"בוקר טוב","speaker":"1","is_final":true}]}'
        )
        self.assertEqual(bridge._full_text().strip(), 'שלום מה שלומךבוקר טוב')
        self.assertEqual(
            bridge._speaker_text(),
            'דובר 1: שלום\nדובר 2: מה שלומך\nדובר 1: בוקר טוב',
        )


if __name__ == '__main__':
    unittest.main()
