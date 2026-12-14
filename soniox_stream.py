"""Live Soniox session for a Windows helper that asked for engine=soniox.

PCM stays 16 kHz mono int16. The browser and older helpers never reach this
module. The key is read from the environment and is not logged.
"""

from __future__ import annotations

import json
import logging
import threading

from soniox_transcribe import soniox_api_key, spoken_text

logger = logging.getLogger(__name__)

SONIOX_WS_URL = 'wss://stt-rt.soniox.com/transcribe-websocket'
SONIOX_RT_MODEL = 'stt-rt-v6'


def _join_tokens(tokens) -> tuple[str, str]:
    final_parts = []
    live_parts = []
    for token in tokens or []:
        piece = spoken_text(token.get('text'))
        if token.get('is_final'):
            final_parts.append(piece)
        else:
            live_parts.append(piece)
    return ''.join(final_parts), ''.join(live_parts)


class SonioxStreamBridge:
    """Same calls as the Amazon bridge, backed by the Soniox realtime socket."""

    def __init__(self, *, send, log_label: str = '', sample_rate_hz: int = 16000):
        self._send = send
        self._log_label = log_label or 'soniox'
        self._sample_rate = 16000 if int(sample_rate_hz or 16000) != 16000 else 16000
        self._alive = True
        self._ready = False
        self._error = None
        self._prefix = ''
        self._final_text = ''
        self._live_tail = ''
        self._pending = bytearray()
        self._ws = None
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        self._finished = threading.Event()
        self._audio_chunks_received = 0
        self._last_audio_rms = 0
        self._last_audio_peak = 0
        self._last_partial_text = ''

    def send_connected(self) -> None:
        self._emit({
            'type': 'connected',
            'engine': 'soniox',
            'source': 'live',
        })

    def handle_start_config(self, cfg: dict) -> None:
        cfg = cfg or {}
        try:
            rate = int(cfg.get('sample_rate_hz') or 16000)
        except (TypeError, ValueError):
            rate = 16000
        self._sample_rate = 16000 if rate != 16000 else rate
        self._prefix = str(cfg.get('committed_transcript') or cfg.get('transcript_prefix') or '').strip()
        key = soniox_api_key()
        if not key:
            self._fail('soniox_not_configured', 'SONIOX_API_KEY is not set')
            return
        lang = str(cfg.get('language_code') or cfg.get('preferred_language') or 'he-IL')
        identify = bool(
            cfg.get('identify_multiple_languages')
            if 'identify_multiple_languages' in cfg
            else cfg.get('identifyMultipleLanguages')
        )
        if identify:
            hints = ['he', 'en']
        else:
            hints = ['en'] if lang.lower().startswith('en') else ['he']
        self._emit({
            'type': 'starting',
            'engine': 'soniox',
            'source': 'live',
            'identify_multiple_languages': identify,
            'language_hints': list(hints),
        })
        from aws_transcribe_stream import _start_real_os_thread
        try:
            _start_real_os_thread(lambda: self._run(key, hints, identify), 'soniox-live')
        except Exception:
            logger.exception('soniox live thread failed to start')
            self._fail('soniox_connect_failed', 'Could not start the Soniox live session')

    def handle_audio(self, chunk) -> None:
        if not chunk or not self._alive:
            return
        data = bytes(chunk)
        self._audio_chunks_received += 1
        self._note_level(data)
        if not self._ready or self._ws is None:
            self._pending.extend(data)
            return
        self._send_audio(data)

    def handle_client_pause(self, cfg: dict | None = None) -> None:
        return

    def close(self) -> None:
        # Stop is close() then finish(). End the audio and let finish wait
        # for the last tokens. Do not drop the socket here.
        self._alive = False
        self._stop.set()
        ws = self._ws
        if ws is not None:
            self._end_stream(ws)

    def finish(self, *, user_id: str = '', reason: str = 'client_stop', **_ignored) -> dict:
        self._stop.set()
        if self._ws is not None:
            self._end_stream(self._ws)
        self._finished.wait(4.0)
        text = self._full_text().strip()
        if self._error and not text:
            return {
                'type': 'error',
                'error': self._error,
                'engine': 'soniox',
                'source': 'live',
                'transcript': '',
            }
        return {
            'type': 'transcript',
            'transcript': text,
            'text': text,
            'engine': 'soniox',
            'source': 'live',
            'error': None,
        }

    def latest_audio_ack(self):
        text = self._full_text().strip()
        if not text:
            return None
        return {
            'type': 'partial',
            'text': text,
            'transcript': text,
            'engine': 'soniox',
            'source': 'live',
        }

    def _full_text(self) -> str:
        parts = [self._prefix, self._final_text, self._live_tail]
        return ''.join(part for part in parts if part)

    def _emit(self, payload: dict) -> None:
        if not self._alive and payload.get('type') not in ('error', 'transcript'):
            return
        try:
            self._send(payload)
        except Exception:
            logger.debug('soniox emit failed', exc_info=True)

    def _fail(self, code: str, message: str) -> None:
        self._error = code
        self._alive = False
        self._finished.set()
        logger.warning('soniox live %s: %s', self._log_label, code)
        self._emit({
            'type': 'error',
            'error': code,
            'message': message,
            'engine': 'soniox',
            'source': 'live',
        })

    def _note_level(self, pcm: bytes) -> None:
        if len(pcm) < 2:
            return
        step = 2 * max(1, len(pcm) // 400)
        total = 0
        count = 0
        peak = 0
        for i in range(0, len(pcm) - 1, step):
            sample = int.from_bytes(pcm[i:i + 2], 'little', signed=True)
            total += sample * sample
            count += 1
            if abs(sample) > peak:
                peak = abs(sample)
        if count:
            self._last_audio_rms = int((total / count) ** 0.5)
            self._last_audio_peak = peak

    def _send_audio(self, data: bytes) -> None:
        with self._send_lock:
            ws = self._ws
            if ws is None:
                self._pending.extend(data)
                return
            try:
                ws.send(data, opcode=2)
            except Exception:
                self._fail('soniox_send_failed', 'The live Soniox connection dropped')

    def _close_ws(self) -> None:
        with self._send_lock:
            ws = self._ws
            self._ws = None
        if ws is None:
            return
        try:
            ws.close()
        except Exception:
            pass

    def _run(self, key: str, hints: list, identify: bool = False) -> None:
        try:
            import websocket
        except Exception:
            self._fail('soniox_client_missing', 'The websocket client is not installed')
            return
        try:
            ws = websocket.create_connection(
                SONIOX_WS_URL,
                header=['Authorization: Bearer ' + key],
                timeout=5,
            )
        except Exception:
            logger.warning('soniox websocket connect failed', exc_info=True)
            self._fail('soniox_connect_failed', 'Could not open the Soniox live session')
            return
        self._ws = ws
        start = {
            'model': SONIOX_RT_MODEL,
            'audio_format': 'pcm_s16le',
            'sample_rate': self._sample_rate,
            'num_channels': 1,
            'language_hints': list(hints or ['he']),
            'enable_language_identification': bool(identify),
            'enable_endpoint_detection': True,
        }
        try:
            with self._send_lock:
                ws.send(json.dumps(start))
        except Exception:
            self._fail('soniox_connect_failed', 'Could not start the Soniox live session')
            self._close_ws()
            return
        self._ready = True
        self._emit({'type': 'ready', 'engine': 'soniox', 'source': 'live'})
        if self._pending:
            pending = bytes(self._pending)
            self._pending.clear()
            self._send_audio(pending)
        try:
            self._read_loop(ws)
        finally:
            self._finished.set()
            self._close_ws()

    def _read_loop(self, ws) -> None:
        while self._alive and not self._stop.is_set():
            try:
                message = ws.recv()
            except Exception as exc:
                if self._stop.is_set() or not self._alive:
                    break
                name = type(exc).__name__
                if 'Timeout' in name:
                    self._ping(ws)
                    continue
                self._fail('soniox_disconnected', 'The live Soniox connection closed')
                return
            if message is None:
                break
            if isinstance(message, (bytes, bytearray)):
                continue
            self._on_message(str(message))
        self._end_stream(ws)
        deadline_spins = 0
        while deadline_spins < 8:
            try:
                message = ws.recv()
            except Exception:
                break
            if isinstance(message, str) and self._on_message(message):
                break
            deadline_spins += 1

    def _ping(self, ws) -> None:
        with self._send_lock:
            try:
                ws.send(json.dumps({'type': 'ping', 'id': 1}))
            except Exception:
                pass

    def _end_stream(self, ws) -> None:
        with self._send_lock:
            try:
                ws.send(b'', opcode=2)
            except Exception:
                pass

    def _on_message(self, raw: str) -> bool:
        try:
            data = json.loads(raw)
        except Exception:
            return False
        if not isinstance(data, dict):
            return False
        if data.get('error_code') or data.get('error_message'):
            self._fail('soniox_error', 'Soniox rejected the live session')
            return True
        kind = str(data.get('type') or '')
        if kind in ('pong', 'ping'):
            return False
        final_piece, live_tail = _join_tokens(data.get('tokens') or [])
        if final_piece:
            self._final_text += final_piece
        if 'tokens' in data:
            self._live_tail = live_tail
        text = self._full_text().strip()
        if text and text != self._last_partial_text:
            self._last_partial_text = text
            self._emit({
                'type': 'partial',
                'text': text,
                'transcript': text,
                'engine': 'soniox',
                'source': 'live',
            })
        return bool(data.get('finished'))
