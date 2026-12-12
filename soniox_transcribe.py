"""Soniox file transcription for the Windows-helper test.

The key stays in SONIOX_API_KEY. Audio is uploaded, transcribed with the
async model, then the file and the transcription are deleted. Nothing here
calls Amazon.
"""

from __future__ import annotations

import io
import logging
import os
import re
import time
import wave

import requests

logger = logging.getLogger(__name__)

SONIOX_API_BASE = 'https://api.soniox.com'
SONIOX_ASYNC_MODEL = 'stt-async-v6'
# Endpoint markers such as <end> are not speech. They must not be typed into Clicks.
_SPECIAL_TOKEN = re.compile(r'<[^>\s]+>')


def spoken_text(value) -> str:
    return _SPECIAL_TOKEN.sub('', str(value or ''))


class SonioxError(Exception):
    def __init__(self, code: str, message: str = ''):
        self.code = code
        super().__init__(message or code)


def soniox_api_key() -> str:
    return str(os.environ.get('SONIOX_API_KEY') or '').strip()


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(int(sample_rate or 16000))
        wav.writeframes(pcm or b'')
    return buf.getvalue()


def text_for_window(tokens, start_ms: int, end_ms: int) -> str:
    parts = []
    for token in tokens or []:
        try:
            start = int(token.get('start_ms') or 0)
        except (TypeError, ValueError):
            start = 0
        if start_ms <= start < end_ms:
            parts.append(spoken_text(token.get('text')))
    return ''.join(parts).strip()


def fill_gap_transcript(transcript: str, gaps, full_text: str, tokens) -> str:
    """Replace gap placeholders with Soniox text.

    A single gap is the helper's whole-recording fallback, so it gets the
    full transcript. Several gaps are sliced by token timestamps.
    """
    gap_list = list(gaps or [])
    text = str(full_text or '').strip()
    if len(gap_list) <= 1:
        if len(gap_list) == 1:
            placeholder = str(gap_list[0].get('placeholder') or '')
            if placeholder and placeholder in (transcript or ''):
                return (transcript or '').replace(placeholder, text, 1)
        return text
    out = transcript or ''
    for gap in gap_list:
        try:
            start_ms = int(gap.get('startMs') if gap.get('startMs') is not None else gap.get('start_ms') or 0)
            end_ms = int(gap.get('endMs') if gap.get('endMs') is not None else gap.get('end_ms') or 0)
        except (TypeError, ValueError):
            continue
        piece = text_for_window(tokens, start_ms, end_ms)
        placeholder = str(gap.get('placeholder') or '')
        if placeholder and placeholder in out:
            out = out.replace(placeholder, piece, 1)
    return out.strip()


def _headers(key: str) -> dict:
    return {'Authorization': 'Bearer ' + key}


def _delete(path: str, key: str) -> None:
    try:
        requests.delete(SONIOX_API_BASE + path, headers=_headers(key), timeout=20)
    except Exception:
        logger.warning('soniox delete failed for %s', path.split('/')[-1])


def transcribe_bytes(
    audio: bytes,
    *,
    filename: str = 'visit.wav',
    client_reference_id: str = '',
    timeout_sec: float = 160,
    language_hints: list | None = None,
    identify_language: bool = True,
) -> dict:
    """Upload, wait, return text, then delete the Soniox file and job."""
    key = soniox_api_key()
    if not key:
        raise SonioxError('soniox_not_configured', 'SONIOX_API_KEY is not set')
    if not audio:
        raise SonioxError('empty_audio', 'No audio to transcribe')

    file_id = ''
    transcription_id = ''
    try:
        uploaded = requests.post(
            SONIOX_API_BASE + '/v1/files',
            headers=_headers(key),
            files={'file': (filename or 'visit.wav', audio)},
            timeout=60,
        )
        if uploaded.status_code >= 400:
            raise SonioxError('soniox_upload_failed', 'Soniox rejected the audio file')
        file_id = str((uploaded.json() or {}).get('id') or '')
        if not file_id:
            raise SonioxError('soniox_upload_failed', 'Soniox did not return a file id')

        created = requests.post(
            SONIOX_API_BASE + '/v1/transcriptions',
            headers={**_headers(key), 'Content-Type': 'application/json'},
            json={
                'model': SONIOX_ASYNC_MODEL,
                'file_id': file_id,
                'language_hints': list(language_hints or ['he', 'en']),
                'enable_language_identification': bool(identify_language),
                'client_reference_id': str(client_reference_id or '')[:128],
            },
            timeout=30,
        )
        if created.status_code >= 400:
            raise SonioxError('soniox_transcribe_failed', 'Soniox did not start the transcription')
        transcription_id = str((created.json() or {}).get('id') or '')
        if not transcription_id:
            raise SonioxError('soniox_transcribe_failed', 'Soniox did not return a transcription id')

        deadline = time.monotonic() + max(10.0, float(timeout_sec))
        status = ''
        while time.monotonic() < deadline:
            polled = requests.get(
                SONIOX_API_BASE + '/v1/transcriptions/' + transcription_id,
                headers=_headers(key),
                timeout=20,
            )
            if polled.status_code >= 400:
                raise SonioxError('soniox_transcribe_failed', 'Soniox status check failed')
            body = polled.json() or {}
            status = str(body.get('status') or '')
            if status == 'completed':
                break
            if status == 'error':
                raise SonioxError('soniox_transcribe_failed', 'Soniox could not transcribe this recording')
            time.sleep(1)
        else:
            raise SonioxError('soniox_timeout', 'Soniox did not finish in time')

        transcript = requests.get(
            SONIOX_API_BASE + '/v1/transcriptions/' + transcription_id + '/transcript',
            headers=_headers(key),
            timeout=30,
        )
        if transcript.status_code >= 400:
            raise SonioxError('soniox_transcribe_failed', 'Soniox did not return the transcript')
        payload = transcript.json() or {}
        return {
            'text': spoken_text(payload.get('text')).strip(),
            'tokens': payload.get('tokens') or [],
            'source': 'file',
            'engine': 'soniox',
        }
    finally:
        if transcription_id:
            _delete('/v1/transcriptions/' + transcription_id, key)
        if file_id:
            _delete('/v1/files/' + file_id, key)
