"""Live Soniox session for a Windows helper that asked for engine=soniox.

PCM stays 16 kHz mono int16. The browser and older helpers never reach this
module. The key is read from the environment and is not logged.
"""

from __future__ import annotations

import json
import logging
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlparse

from soniox_transcribe import (
    soniox_api_key,
    soniox_speaker_transcript,
    soniox_speaker_turns,
    spoken_text,
)

logger = logging.getLogger(__name__)

SONIOX_WS_URL = 'wss://stt-rt.soniox.com/transcribe-websocket'
SONIOX_RT_MODEL = 'stt-rt-v6'
# Handshake can exceed a few seconds when the hub is busy. A 5s connect timeout
# made the first live start fail, then the page jumped between resume and listen.
SONIOX_CONNECT_TIMEOUT_SEC = 12.0
SONIOX_RECV_TIMEOUT_SEC = 2.0
# Soniox closes a live stream after 20s with no client message. Ping earlier than that.
SONIOX_PING_SEC = 8.0
SONIOX_PING_DEAD_SEC = 15.0
SONIOX_RECONNECT_LIMIT = 4
SONIOX_STABLE_RESET_SEC = 15.0


def _real_threading_lock():
    try:
        from gevent import monkey
        lock_cls = monkey.get_original('threading', 'Lock')
        if lock_cls is not None:
            return lock_cls()
    except Exception:
        pass
    return threading.Lock()


def _real_threading_event():
    try:
        from gevent import monkey
        event_cls = monkey.get_original('threading', 'Event')
        if event_cls is not None:
            return event_cls()
    except Exception:
        pass
    return threading.Event()


def _is_timeout_exc(exc: BaseException) -> bool:
    name = type(exc).__name__
    if 'Timeout' in name or name in ('timeout', 'TimeoutError'):
        return True
    text = str(exc or '').lower()
    return 'timed out' in text or 'timeout' in text


def _unpatched_tls_socket(url: str, timeout: float):
    """Open TLS with the original sockets so the live thread is not tied to the gevent hub."""
    parsed = urlparse(url)
    host = parsed.hostname or ''
    port = int(parsed.port or 443)
    create_connection = socket.create_connection
    ssl_context_cls = ssl.create_default_context
    try:
        from gevent import monkey
        if monkey.is_module_patched('socket'):
            create_connection = monkey.get_original('socket', 'create_connection') or create_connection
        if monkey.is_module_patched('ssl'):
            ssl_context_cls = monkey.get_original('ssl', 'create_default_context') or ssl_context_cls
    except Exception:
        pass
    raw = create_connection((host, port), timeout=timeout)
    try:
        context = ssl_context_cls()
        return context.wrap_socket(raw, server_hostname=host)
    except Exception:
        try:
            raw.close()
        except Exception:
            pass
        raise


def _open_soniox_websocket(api_key: str):
    import websocket

    sock = None
    try:
        sock = _unpatched_tls_socket(SONIOX_WS_URL, SONIOX_CONNECT_TIMEOUT_SEC)
        ws = websocket.create_connection(
            SONIOX_WS_URL,
            header=['Authorization: Bearer ' + api_key],
            timeout=SONIOX_CONNECT_TIMEOUT_SEC,
            socket=sock,
        )
        sock = None
        try:
            ws.settimeout(SONIOX_RECV_TIMEOUT_SEC)
        except Exception:
            pass
        return ws
    except Exception:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        raise


_SPEAKER_LINE_RE = re.compile(r'^(?:דובר|Speaker)\s+\S+\s*:\s*(.*)$', re.IGNORECASE)


def _committed_prefixes(committed: str) -> tuple[str, str]:
    """Split a visible live transcript into plain prefix and speaker prefix."""
    raw = str(committed or '').strip()
    if not raw:
        return '', ''
    plain_lines = []
    for line in raw.splitlines():
        piece = line.strip()
        if not piece:
            continue
        match = _SPEAKER_LINE_RE.match(piece)
        plain_lines.append((match.group(1) if match else piece).strip())
    plain = ' '.join(part for part in plain_lines if part).strip()
    return plain or raw, raw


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
        self._final_tokens = []
        self._live_tokens = []
        self._speaker_hebrew = True
        self._speaker_prefix = ''
        self._key = ''
        self._hints = ['he']
        self._identify = False
        self._reconnects = 0
        self._last_rx = 0.0
        self._ping_sent_at = 0.0
        self._ping_id = 0
        self._session_opened_at = 0.0
        self._pending = bytearray()
        self._ws = None
        self._send_lock = _real_threading_lock()
        self._stop = _real_threading_event()
        self._finished = _real_threading_event()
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
        committed = str(cfg.get('committed_transcript') or cfg.get('transcript_prefix') or '').strip()
        if committed:
            try:
                from siteapp import _apply_medical_term_glossary
                committed = _apply_medical_term_glossary(committed)
            except Exception:
                logger.debug('soniox committed glossary failed', exc_info=True)
        self._prefix, self._speaker_prefix = _committed_prefixes(committed)
        if committed:
            logger.info('soniox live %s: seeded committed_len=%d', self._log_label, len(committed))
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
        self._speaker_hebrew = not lang.lower().startswith('en')
        self._key = key
        self._hints = list(hints)
        self._identify = identify
        self._emit({
            'type': 'starting',
            'engine': 'soniox',
            'source': 'live',
            'identify_multiple_languages': identify,
            'language_hints': list(hints),
        })
        from aws_transcribe_stream import _start_real_os_thread
        try:
            _start_real_os_thread(self._run, 'soniox-live')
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
        # for the last tokens. Shorten the recv wait so stop is not stuck
        # behind the live read timeout.
        self._alive = False
        self._stop.set()
        ws = self._ws
        if ws is not None:
            self._end_stream(ws)
            try:
                ws.settimeout(0.4)
            except Exception:
                pass

    def _wait_finished(self, timeout_sec: float) -> None:
        deadline = time.monotonic() + max(0.1, float(timeout_sec))
        sleep = time.sleep
        try:
            from gevent import monkey
            import gevent
            if monkey.is_module_patched('threading'):
                sleep = gevent.sleep
        except Exception:
            pass
        while not self._finished.is_set() and time.monotonic() < deadline:
            sleep(0.05)

    def finish(self, *, user_id: str = '', reason: str = 'client_stop', **_ignored) -> dict:
        self._stop.set()
        if self._ws is not None:
            self._end_stream(self._ws)
        # A real Event.wait() on the gevent hub misses the live thread's set()
        # and stalls stop for the whole timeout. Poll so the hub can keep running.
        self._wait_finished(4.0)
        text = self._full_text().strip()
        speaker_text = self._speaker_text()
        if self._error and not text:
            return {
                'type': 'error',
                'error': self._error,
                'engine': 'soniox',
                'source': 'live',
                'transcript': '',
            }
        payload = {
            'type': 'transcript',
            'transcript': text,
            'text': text,
            'engine': 'soniox',
            'source': 'live',
            'error': None,
        }
        if speaker_text:
            payload['speaker_transcript'] = speaker_text
            payload['speaker_text'] = speaker_text
            payload['segments'] = self._speaker_segments()
        return payload

    def latest_audio_ack(self):
        text = self._full_text().strip()
        if not text:
            return None
        payload = {
            'type': 'partial',
            'text': text,
            'transcript': text,
            'engine': 'soniox',
            'source': 'live',
        }
        speaker_text = self._speaker_text()
        if speaker_text:
            payload['speaker_text'] = speaker_text
            payload['segments'] = self._speaker_segments()
        return payload

    def _full_text(self) -> str:
        parts = [self._prefix, self._final_text, self._live_tail]
        return ''.join(part for part in parts if part)

    def _speaker_segments(self) -> list:
        return soniox_speaker_turns(list(self._final_tokens) + list(self._live_tokens))

    def _speaker_text(self) -> str:
        labeled = soniox_speaker_transcript(
            list(self._final_tokens) + list(self._live_tokens),
            hebrew=self._speaker_hebrew,
        )
        parts = [str(self._speaker_prefix or '').strip(), labeled]
        return '\n'.join(part for part in parts if part)

    def _commit_for_resume(self) -> None:
        """Keep the text already shown, then start the next Soniox socket clean."""
        plain = self._full_text().strip()
        speaker = self._speaker_text()
        if plain:
            self._prefix = plain
        if speaker:
            self._speaker_prefix = speaker
        self._final_text = ''
        self._live_tail = ''
        self._final_tokens = []
        self._live_tokens = []
        self._last_partial_text = ''
        self._ready = False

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
        dropped = None
        with self._send_lock:
            ws = self._ws
            if ws is None:
                self._pending.extend(data)
                return
            try:
                ws.send(data, opcode=2)
            except Exception:
                logger.warning('soniox live %s: audio send failed', self._log_label)
                self._ready = False
                self._pending.extend(data)
                dropped = ws
                self._ws = None
        if dropped is not None:
            try:
                dropped.close()
            except Exception:
                pass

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

    def _run(self) -> None:
        try:
            import websocket  # noqa: F401
        except Exception:
            self._fail('soniox_client_missing', 'The websocket client is not installed')
            self._finished.set()
            return
        resumed = False
        try:
            while self._alive and not self._stop.is_set():
                if not self._open_session(resumed):
                    if self._stop.is_set() or not self._alive:
                        break
                    if not self._schedule_reconnect('soniox_connect_failed'):
                        return
                    resumed = True
                    continue
                self._read_loop(self._ws)
                self._ready = False
                self._close_ws()
                if self._stop.is_set() or not self._alive:
                    break
                if not self._schedule_reconnect('soniox_disconnected'):
                    return
                resumed = True
        finally:
            self._finished.set()
            self._close_ws()

    def _open_session(self, resumed: bool) -> bool:
        try:
            ws = _open_soniox_websocket(self._key)
        except Exception:
            logger.warning('soniox websocket connect failed', exc_info=True)
            return False
        self._ws = ws
        start = {
            'model': SONIOX_RT_MODEL,
            'audio_format': 'pcm_s16le',
            'sample_rate': self._sample_rate,
            'num_channels': 1,
            'language_hints': list(self._hints or ['he']),
            'enable_language_identification': bool(self._identify),
            'enable_endpoint_detection': True,
            'enable_speaker_diarization': False,
        }
        try:
            with self._send_lock:
                ws.send(json.dumps(start))
        except Exception:
            logger.warning('soniox start message failed', exc_info=True)
            self._close_ws()
            return False
        self._ready = True
        self._last_rx = time.monotonic()
        self._session_opened_at = self._last_rx
        self._ping_sent_at = 0.0
        self._emit({
            'type': 'ready',
            'engine': 'soniox',
            'source': 'live',
            'resumed': bool(resumed),
        })
        if self._pending:
            pending = bytes(self._pending)
            self._pending.clear()
            self._send_audio(pending)
        return True

    def _schedule_reconnect(self, reason: str) -> bool:
        self._reconnects += 1
        if self._reconnects > SONIOX_RECONNECT_LIMIT:
            self._fail(reason, 'The live Soniox connection closed')
            return False
        self._commit_for_resume()
        logger.warning(
            'soniox live %s: %s, reconnecting (%s/%s)',
            self._log_label,
            reason,
            self._reconnects,
            SONIOX_RECONNECT_LIMIT,
        )
        self._emit({
            'type': 'resuming',
            'engine': 'soniox',
            'source': 'live',
            'reason': reason,
        })
        time.sleep(min(0.4 * self._reconnects, 1.5))
        return self._alive and not self._stop.is_set()

    def _read_loop(self, ws) -> None:
        last_ping = time.monotonic()
        while self._alive and not self._stop.is_set():
            now = time.monotonic()
            if now - last_ping >= SONIOX_PING_SEC:
                self._ping(ws)
                last_ping = now
            if (
                self._ping_sent_at
                and now - self._ping_sent_at >= SONIOX_PING_DEAD_SEC
                and now - self._last_rx >= SONIOX_PING_DEAD_SEC
            ):
                logger.warning('soniox live %s: no reply after ping', self._log_label)
                return
            try:
                message = ws.recv()
            except Exception as exc:
                if self._stop.is_set() or not self._alive:
                    break
                if _is_timeout_exc(exc):
                    continue
                logger.warning('soniox live %s: socket closed (%s)', self._log_label, type(exc).__name__)
                return
            if message is None:
                return
            self._last_rx = time.monotonic()
            self._ping_sent_at = 0.0
            if self._session_opened_at and (self._last_rx - self._session_opened_at) >= SONIOX_STABLE_RESET_SEC:
                self._reconnects = 0
            if isinstance(message, (bytes, bytearray)):
                continue
            outcome = self._on_message(str(message))
            if outcome == 'reconnect':
                return
            if outcome:
                break
        if self._stop.is_set() or not self._alive:
            self._end_stream(ws)
            deadline = time.monotonic() + 1.2
            while time.monotonic() < deadline:
                try:
                    message = ws.recv()
                except Exception:
                    break
                if message is None:
                    break
                if isinstance(message, str) and self._on_message(message):
                    break
            try:
                ws.close()
            except Exception:
                pass

    def _ping(self, ws) -> None:
        self._ping_id += 1
        with self._send_lock:
            try:
                ws.send(json.dumps({'type': 'ping', 'id': self._ping_id}))
                if not self._ping_sent_at:
                    self._ping_sent_at = time.monotonic()
            except Exception:
                logger.warning('soniox live %s: ping failed', self._log_label)

    def _end_stream(self, ws) -> None:
        with self._send_lock:
            try:
                ws.send(b'', opcode=2)
            except Exception:
                pass

    def _on_message(self, raw: str):
        try:
            data = json.loads(raw)
        except Exception:
            return False
        if not isinstance(data, dict):
            return False
        if data.get('error_code') or data.get('error_message'):
            code = str(data.get('error_code') or '')
            message = str(data.get('error_message') or '')
            if code in ('408', 'request_timeout') or 'timeout' in message.lower():
                logger.warning('soniox live %s: idle timeout, reconnecting', self._log_label)
                return 'reconnect'
            self._fail('soniox_error', 'Soniox rejected the live session')
            return True
        kind = str(data.get('type') or '')
        if kind in ('pong', 'ping'):
            return False
        tokens = data.get('tokens') or []
        final_piece, live_tail = _join_tokens(tokens)
        if final_piece:
            self._final_text += final_piece
        if 'tokens' in data:
            self._live_tail = live_tail
            for token in tokens:
                if isinstance(token, dict) and token.get('is_final'):
                    self._final_tokens.append(token)
            self._live_tokens = [
                token for token in tokens
                if isinstance(token, dict) and not token.get('is_final')
            ]
        text = self._full_text().strip()
        speaker_text = self._speaker_text()
        signature = text + '\n' + speaker_text
        if text and signature != self._last_partial_text:
            self._last_partial_text = signature
            payload = {
                'type': 'partial',
                'text': text,
                'transcript': text,
                'engine': 'soniox',
                'source': 'live',
            }
            if speaker_text:
                payload['speaker_text'] = speaker_text
                payload['segments'] = self._speaker_segments()
            self._emit(payload)
        return bool(data.get('finished'))
