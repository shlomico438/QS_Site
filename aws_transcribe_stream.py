"""Real-time medical transcription via AWS Transcribe Streaming.

Primary transport: Socket.IO events (medical_transcribe_*), same origin as job updates.
Fallback: raw WebSocket /ws/transcribe (local dev; may not work behind some CDNs).

Socket.IO protocol:
  - Client emits medical_transcribe_start {language_code, sample_rate_hz}
  - Server emits medical_transcribe_event {type: connected|starting|ready|partial|parked|resuming|error|transcript}
  - Client emits medical_transcribe_audio (binary PCM int16 mono)
  - Client emits medical_transcribe_stop

Silence keepalive (default on): the AWS feed loop sends ~100ms of PCM silence
after ~8s with no AudioEvents so AWS does not 15s-timeout when Socket.IO
polling stalls. A watchdog thread does the same from last client audio. Long
true idle still parks; the next spoken audio starts a new session.

WebSocket protocol (/ws/transcribe):
  1. Optional JSON text frame to start: {"action":"start","sample_rate_hz":16000}
  2. Binary frames: PCM int16 mono audio (default 16 kHz)
  3. JSON {"action":"stop"} or WebSocket close → server sends final JSON:
     {"type":"transcript","transcript":"...","partials":[...],"error":null}

Requires: pip install amazon-transcribe
IAM: transcribe:StartStreamTranscription
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import uuid
from typing import Callable, List, Optional

from amazon_transcribe.client import TranscribeStreamingClient
from amazon_transcribe.handlers import TranscriptResultStreamHandler
from amazon_transcribe.model import TranscriptEvent
from flask import Flask, jsonify, request

try:
    from geventwebsocket.exceptions import WebSocketError
except ImportError:  # pragma: no cover
    WebSocketError = Exception  # type: ignore

logger = logging.getLogger(__name__)

try:
    from gevent import monkey as _gevent_monkey
    _REAL_THREAD = _gevent_monkey.get_original('threading', 'Thread')
    _REAL_LOCK = _gevent_monkey.get_original('threading', 'Lock')
    _REAL_EVENT = _gevent_monkey.get_original('threading', 'Event')
    _REAL_START_NEW_THREAD = _gevent_monkey.get_original('_thread', 'start_new_thread')
    _REAL_QUEUE = _gevent_monkey.get_original('queue', 'Queue')
    _REAL_QUEUE_EMPTY = _gevent_monkey.get_original('queue', 'Empty')
    _REAL_QUEUE_FULL = _gevent_monkey.get_original('queue', 'Full')
    # gevent ≥21 patches asyncio.new_event_loop() to return a GeventSelectorEventLoop that
    # must run on the gevent hub (main thread).  Running it from an OS thread deadlocks on the
    # first I/O await.  Grab the original selector so we can build a real asyncio loop.
    _REAL_SELECTOR_CLASS = _gevent_monkey.get_original('selectors', 'DefaultSelector')
    _REAL_SLEEP = _gevent_monkey.get_original('time', 'sleep')
    # Capture the main gevent hub at import time (we are on the main thread here).
    # Cross-thread hops must use loop.run_callback_threadsafe — run_callback() is
    # not safe from the AWS OS thread and can leave partials queued until a later
    # network event (15s UI freeze, then a burst).
    import gevent as _gevent_mod
    _MAIN_GEVENT_HUB = _gevent_mod.get_hub()
except Exception:  # pragma: no cover
    import selectors as _selectors_mod
    _REAL_THREAD = threading.Thread
    _REAL_LOCK = threading.Lock
    _REAL_EVENT = threading.Event
    _REAL_QUEUE = queue.Queue
    _REAL_QUEUE_EMPTY = queue.Empty
    _REAL_QUEUE_FULL = queue.Full
    _REAL_SELECTOR_CLASS = _selectors_mod.DefaultSelector
    _REAL_SLEEP = time.sleep
    _MAIN_GEVENT_HUB = None
    try:
        import _thread
        _REAL_START_NEW_THREAD = _thread.start_new_thread
    except Exception:
        _REAL_START_NEW_THREAD = None

def _patch_amazon_transcribe_real_locks() -> None:
    """amazon-transcribe uses threading.Lock between AWS CRT callbacks and asyncio.

    After gevent monkey.patch_all(), those locks cannot be acquired from the AWS OS
    thread (LoopExit / 'int' has no attribute 'pending'). The client already got
    'ready' and then never receives partials.
    """
    try:
        from amazon_transcribe import httpsession as _hs
        _orig_init = _hs.AwsCrtHttpResponse.__init__

        def _init(self, *args, **kwargs):
            _orig_init(self, *args, **kwargs)
            self._chunk_lock = _REAL_LOCK()

        _hs.AwsCrtHttpResponse.__init__ = _init  # type: ignore[method-assign]
        logger.info('amazon_transcribe HTTP chunk lock using real threading.Lock')
    except Exception:
        logger.warning('failed to patch amazon_transcribe locks', exc_info=True)

_patch_amazon_transcribe_real_locks()


def _start_real_os_thread(target: Callable[[], None], name: str) -> None:
    """Start target in a real OS thread, bypassing gevent-patched Thread.start()."""
    def _runner() -> None:
        try:
            threading.current_thread().name = name
        except Exception:
            pass
        target()

    if _REAL_START_NEW_THREAD is not None:
        _REAL_START_NEW_THREAD(_runner, ())
        return
    worker = _REAL_THREAD(target=_runner, name=name, daemon=True)
    worker.start()

DEFAULT_LANGUAGE = 'he-IL'
DEFAULT_SAMPLE_RATE = 16000
# Drop oldest PCM if AWS/socket lags so the deque cannot pin the GIL/RAM.
_AUDIO_DEQUE_MAX_BYTES = 16000 * 2 * 6  # ~6s of 16 kHz mono int16
_AUDIO_PENDING_MAX_CHUNKS = 80
# Doctors often mix Hebrew + English mid-visit. IdentifyMultipleLanguages needs ≥2 options
# and language_code must be omitted (see amazon-transcribe StartStreamTranscription).
DEFAULT_LANGUAGE_OPTIONS = ('he-IL', 'en-US')


def _aws_max_audio_event_bytes(sample_rate_hz: int = DEFAULT_SAMPLE_RATE) -> int:
    """Max PCM bytes per AWS AudioEvent.

    AWS recommends 50–200ms frames. Socket.IO polling may batch ~1.5s for fewer HTTP
    POSTs; those must be split before send_audio_event or AWS returns:
    BadRequestException: Your stream is too big.
    """
    try:
        ms = max(50, min(200, int(os.environ.get('AWS_TRANSCRIBE_FRAME_MS', '100') or 100)))
    except (TypeError, ValueError):
        ms = 100
    rate = max(8000, int(sample_rate_hz or DEFAULT_SAMPLE_RATE))
    # PCM16 mono: 2 bytes/sample; keep even length.
    return max(320, ((rate * 2 * ms) // 1000) & ~1)


def _iter_aws_audio_frames(chunk: bytes, max_bytes: int):
    """Yield PCM frames small enough for one AWS Transcribe AudioEvent."""
    if not chunk:
        return
    max_bytes = max(2, int(max_bytes) & ~1)
    raw = bytes(chunk)
    if len(raw) % 2:
        raw = raw[:-1]
    for i in range(0, len(raw), max_bytes):
        frame = raw[i:i + max_bytes]
        if frame:
            yield frame


def _env_truthy(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == '':
        return bool(default)
    return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')


def medical_transcribe_identify_multiple_languages() -> bool:
    """Default on (he-IL + en-US). Set MEDICAL_TRANSCRIBE_IDENTIFY_MULTIPLE_LANGUAGES=false for fixed language_code."""
    return _env_truthy('MEDICAL_TRANSCRIBE_IDENTIFY_MULTIPLE_LANGUAGES', True)


def medical_transcribe_language_options() -> List[str]:
    raw = (
        os.environ.get('MEDICAL_TRANSCRIBE_LANGUAGE_OPTIONS')
        or ','.join(DEFAULT_LANGUAGE_OPTIONS)
    )
    opts = []
    seen = set()
    for part in str(raw).split(','):
        code = part.strip()
        if not code:
            continue
        key = code.lower()
        if key in seen:
            continue
        seen.add(key)
        opts.append(code)
    if len(opts) < 2:
        opts = list(DEFAULT_LANGUAGE_OPTIONS)
    return opts


def medical_transcribe_preferred_language() -> str:
    return (
        os.environ.get('MEDICAL_TRANSCRIBE_PREFERRED_LANGUAGE')
        or os.environ.get('MEDICAL_TRANSCRIBE_STREAM_LANGUAGE')
        or DEFAULT_LANGUAGE
    ).strip() or DEFAULT_LANGUAGE


def medical_transcribe_partial_results_stabilization() -> bool:
    """Stabilize live partials so earlier words flicker less (AWS EnablePartialResultsStabilization)."""
    return _env_truthy('MEDICAL_TRANSCRIBE_PARTIAL_RESULTS_STABILIZATION', True)


def medical_transcribe_partial_results_stability() -> str:
    """low | medium | high — higher = less flicker, can trade some accuracy. AWS default is high."""
    raw = (
        os.environ.get('MEDICAL_TRANSCRIBE_PARTIAL_RESULTS_STABILITY') or 'high'
    ).strip().lower()
    if raw not in ('low', 'medium', 'high'):
        return 'high'
    return raw
_TRANSCRIBE_STREAM_REGION_FALLBACK = 'eu-west-1'
# Amazon Transcribe Streaming is not available in every AWS/SageMaker region.
# Keep this allowlist separate from AWS_REGION because medical SageMaker runs in eu-north-1.
_TRANSCRIBE_STREAM_SUPPORTED_REGIONS = {
    'af-south-1',
    'ap-northeast-1',
    'ap-northeast-2',
    'ap-south-1',
    'ap-southeast-1',
    'ap-southeast-2',
    'ca-central-1',
    'eu-central-1',
    'eu-west-1',
    'eu-west-2',
    'sa-east-1',
    'us-east-1',
    'us-east-2',
    'us-gov-east-1',
    'us-gov-west-1',
    'us-west-2',
}
# AWS regions (not R2 "auto", not full endpoint URLs).
_AWS_REGION_RE = re.compile(
    r'^[a-z]{2}(-gov)?-(east|west|north|south|central|northeast|southeast|southwest|northwest)-\d+$'
)


def transcribe_stream_region() -> str:
    """AWS region for Transcribe Streaming (never use R2's AWS_REGION=auto)."""
    invalid_sources = []
    unsupported_sources = []
    for key in (
        'MEDICAL_TRANSCRIBE_STREAM_REGION',
        'AWS_TRANSCRIBE_REGION',
        'AWS_REGION',
        'AWS_DEFAULT_REGION',
    ):
        raw = (os.environ.get(key) or '').strip()
        if not raw:
            continue
        if _AWS_REGION_RE.match(raw) and raw in _TRANSCRIBE_STREAM_SUPPORTED_REGIONS:
            return raw
        if _AWS_REGION_RE.match(raw):
            unsupported_sources.append(f'{key}={raw!r}')
        else:
            invalid_sources.append(f'{key}={raw!r}')
    if unsupported_sources:
        logger.warning(
            'Unsupported AWS Transcribe Streaming region env (%s); using %s. '
            'Use a streaming-supported region such as eu-west-1, eu-central-1, or eu-west-2.',
            ', '.join(unsupported_sources),
            _TRANSCRIBE_STREAM_REGION_FALLBACK,
        )
    if invalid_sources:
        logger.warning(
            'Invalid transcribe region env (%s); using %s. '
            'Set MEDICAL_TRANSCRIBE_STREAM_REGION=eu-west-1 (or another AWS Transcribe Streaming region).',
            ', '.join(invalid_sources),
            _TRANSCRIBE_STREAM_REGION_FALLBACK,
        )
    return _TRANSCRIBE_STREAM_REGION_FALLBACK


def normalize_transcribe_region(region: Optional[str]) -> str:
    raw = str(region or '').strip()
    if raw and _AWS_REGION_RE.match(raw) and raw in _TRANSCRIBE_STREAM_SUPPORTED_REGIONS:
        return raw
    if raw and _AWS_REGION_RE.match(raw):
        logger.warning(
            'Unsupported AWS Transcribe Streaming region %r; using %s',
            raw,
            _TRANSCRIBE_STREAM_REGION_FALLBACK,
        )
    return transcribe_stream_region()


DEFAULT_REGION = transcribe_stream_region()

# gevent greenlets must not call patched threading.Thread.start() for the AWS asyncio loop.
_ACTIVE_TRANSCRIBE_SESSIONS = {}
_ACTIVE_TRANSCRIBE_LOCK = _REAL_LOCK()


def _transcribe_max_session_sec() -> float:
    try:
        return max(15.0, float(os.environ.get('MEDICAL_TRANSCRIBE_STREAM_MAX_SEC', '900') or 900))
    except (TypeError, ValueError):
        return 900.0


def _mark_transcribe_active(session: 'AwsTranscribeStreamSession') -> None:
    with _ACTIVE_TRANSCRIBE_LOCK:
        _ACTIVE_TRANSCRIBE_SESSIONS[session.session_id] = {
            'session_id': session.session_id,
            'started_at': session._created_at,
            'accepted_at': time.time(),
            'region': session.region,
            'language_code': session.language_code,
            'sample_rate_hz': session.sample_rate_hz,
        }
        active = len(_ACTIVE_TRANSCRIBE_SESSIONS)
    logger.info('AWS Transcribe active sessions=%d session=%s', active, session.session_id)
    _refresh_ecs_scale_in_protection(active)


def _mark_transcribe_inactive(session: 'AwsTranscribeStreamSession', reason: str) -> None:
    with _ACTIVE_TRANSCRIBE_LOCK:
        _ACTIVE_TRANSCRIBE_SESSIONS.pop(session.session_id, None)
        active = len(_ACTIVE_TRANSCRIBE_SESSIONS)
    logger.info('AWS Transcribe inactive sessions=%d session=%s reason=%s', active, session.session_id, reason)
    _refresh_ecs_scale_in_protection(active)


def _refresh_ecs_scale_in_protection(active: int) -> None:
    """Keep the live task from being the one ECS kills on scale-in (2→1)."""

    def _run() -> None:
        try:
            from ecs_task_protection import sync_ecs_scale_in_protection
            sync_ecs_scale_in_protection(active)
        except Exception:
            logger.debug('ECS scale-in protection sync failed', exc_info=True)

    _REAL_THREAD(target=_run, name='ecs-scale-in-protection', daemon=True).start()


def active_transcribe_sessions_snapshot() -> dict:
    now = time.time()
    with _ACTIVE_TRANSCRIBE_LOCK:
        sessions = []
        for info in _ACTIVE_TRANSCRIBE_SESSIONS.values():
            item = dict(info)
            item['age_sec'] = round(now - float(item.get('accepted_at') or item.get('started_at') or now), 3)
            sessions.append(item)
    return {'active_count': len(sessions), 'sessions': sessions}


def _pcm16_level(chunk: bytes) -> tuple[int, int]:
    """Return RMS and peak for little-endian signed 16-bit PCM."""
    if not chunk:
        return 0, 0
    even_len = len(chunk) - (len(chunk) % 2)
    if even_len <= 0:
        return 0, 0
    pcm = chunk[:even_len]
    total = 0
    peak = 0
    samples = even_len // 2
    for i in range(0, even_len, 2):
        sample = int.from_bytes(pcm[i:i + 2], byteorder='little', signed=True)
        abs_sample = abs(sample)
        total += sample * sample
        if abs_sample > peak:
            peak = abs_sample
    return int((total / samples) ** 0.5) if samples else 0, peak


# Same speech floor as the medical site and Windows helper (RMS 0.02 of full scale).
_LIVE_SPEECH_RMS = int(0.02 * 32768)
_LIVE_LOW_VOLUME_STOP_SEC_DEFAULT = 15 * 60


def _live_low_volume_stop_sec() -> float:
    try:
        return max(1.0, float(os.environ.get('MEDICAL_LIVE_LOW_VOLUME_STOP_SEC', str(_LIVE_LOW_VOLUME_STOP_SEC_DEFAULT)) or _LIVE_LOW_VOLUME_STOP_SEC_DEFAULT))
    except (TypeError, ValueError):
        return float(_LIVE_LOW_VOLUME_STOP_SEC_DEFAULT)


def _live_low_volume_should_stop(bridge, chunk: bytes, now: float | None = None) -> bool:
    """True after continuous low-volume audio reaches the stop window.

    Speech resets the clock. Quiet room audio and silence both count.
    """
    if bridge is None or getattr(bridge, '_low_volume_stopped', False):
        return bool(getattr(bridge, '_low_volume_stopped', False))
    rms, _peak = _pcm16_level(chunk or b'')
    stamp = time.monotonic() if now is None else float(now)
    if rms >= _LIVE_SPEECH_RMS:
        bridge._low_volume_since = 0.0
        return False
    since = float(getattr(bridge, '_low_volume_since', 0.0) or 0.0)
    if since <= 0:
        bridge._low_volume_since = stamp
        return False
    if (stamp - since) < _live_low_volume_stop_sec():
        return False
    bridge._low_volume_stopped = True
    return True


def _stop_live_stream_for_low_volume(sid, bridge) -> dict:
    """Close the live engine after prolonged low volume. Never logs audio."""
    sid = str(sid or '')
    payload = {
        'type': 'error',
        'error': 'low_volume_timeout',
        'ok': False,
        'message': 'Live transcription stopped after 15 minutes of low volume',
    }
    _SOCKETIO_SESSION_OWNERS.pop(sid, None)
    if _SOCKETIO_BRIDGES.get(sid) is bridge:
        _SOCKETIO_BRIDGES.pop(sid, None)
    try:
        send = getattr(bridge, '_send', None)
        if callable(send):
            send(payload)
    except Exception:
        logger.debug('low volume stop emit failed', exc_info=True)
    try:
        close = getattr(bridge, 'close', None)
        if callable(close):
            close()
    except Exception:
        logger.debug('low volume stop close failed', exc_info=True)
    try:
        finish = getattr(bridge, 'finish', None)
        if callable(finish):
            try:
                finish(stop_timeout_sec=2.0)
            except TypeError:
                finish()
    except Exception:
        logger.debug('low volume stop finish failed', exc_info=True)
    logger.info('transcribe low-volume stop sid=%s', sid[:12])
    return payload


_TOKEN_SPLIT = re.compile(r'[\s.,;:!?،۔]+')


def _transcript_tokens(text: str) -> List[str]:
    return [t for t in _TOKEN_SPLIT.split(str(text or '').strip()) if t]


def _norm_phrase(text: str) -> str:
    return ' '.join(_transcript_tokens(text)).lower()


def _drop_leading_tokens(text: str, n_tokens: int) -> str:
    s = str(text or '').strip()
    if n_tokens <= 0:
        return s
    toks = _transcript_tokens(s)
    if n_tokens >= len(toks):
        return ''
    parts = [re.escape(t) for t in toks[:n_tokens]]
    pat = r'^[\s.,;:!?،۔]*' + r'[\s.,;:!?،۔]+'.join(parts) + r'[\s.,;:!?،۔]*'
    return re.sub(pat, '', s, count=1, flags=re.IGNORECASE).strip()


def _collapse_repeated_sentences(text: str) -> str:
    """Drop intra-result repeats like 'Nice. Nice' or 'יפה מאוד. יפה מאוד.'."""
    s = re.sub(r'\s+', ' ', str(text or '').strip())
    if not s:
        return ''
    parts = [p.strip() for p in re.split(r'(?<=[.!?])\s+', s) if p.strip()]
    if len(parts) < 2:
        toks = _transcript_tokens(s)
        n = len(toks)
        if n >= 2 and n % 2 == 0:
            half = n // 2
            if [t.lower() for t in toks[:half]] == [t.lower() for t in toks[half:]]:
                return _drop_leading_tokens(s, half)
        return s
    out: List[str] = [parts[0]]
    for part in parts[1:]:
        prev_toks = _transcript_tokens(out[-1])
        cur_toks = _transcript_tokens(part)
        if not cur_toks:
            continue
        prev_l = [t.lower() for t in prev_toks]
        cur_l = [t.lower() for t in cur_toks]
        if cur_l == prev_l:
            continue
        overlap = 0
        for k in range(min(len(prev_l), len(cur_l)), 0, -1):
            if prev_l[-k:] == cur_l[:k]:
                overlap = k
                break
        if overlap:
            rest = _drop_leading_tokens(part, overlap)
            if rest:
                out.append(rest)
            continue
        out.append(part)
    return ' '.join(out)


def _strip_transcript_overlap(new_text: str, committed: str) -> str:
    """Drop text AWS re-emits when it finalizes one language and starts the next."""
    new = _collapse_repeated_sentences(new_text)
    old = re.sub(r'\s+', ' ', str(committed or '').strip())
    if not new:
        return ''
    if not old:
        return new
    if _norm_phrase(new) == _norm_phrase(old):
        return ''
    if new.startswith(old):
        return new[len(old):].lstrip(' .,;:!?-')
    old_toks = _transcript_tokens(old)
    new_toks = _transcript_tokens(new)
    if not new_toks:
        return new
    old_l = [t.lower() for t in old_toks]
    new_l = [t.lower() for t in new_toks]
    if old_l[-len(new_l):] == new_l:
        return ''
    overlap = 0
    for k in range(min(len(old_l), len(new_l)), 0, -1):
        if old_l[-k:] == new_l[:k]:
            overlap = k
            break
    if not overlap:
        return new
    return _drop_leading_tokens(new, overlap)


_HEBREW_LETTER_RE = re.compile(r'[\u0590-\u05FF]')
_LATIN_LETTER_RE = re.compile(r'[A-Za-z]')
_NEW_LANG_STARTERS = {
    'if', 'i', 'we', 'you', 'he', 'she', 'they', 'it', 'this', 'that',
    'what', 'when', 'why', 'how', 'and', 'but', 'so', 'yes', 'no',
    'ok', 'okay', 'please', 'my', 'me', 'in', 'on', 'for',
}


def _script_kind(text: str) -> str:
    he = len(_HEBREW_LETTER_RE.findall(text or ''))
    la = len(_LATIN_LETTER_RE.findall(text or ''))
    if he == 0 and la == 0:
        return ''
    if he and not la:
        return 'he'
    if la and not he:
        return 'en'
    return 'he' if he >= la else 'en'


def _is_full_script_rewrite(prev_text: str, new_text: str) -> bool:
    """True when AWS re-decodes a finished language span in the other language."""
    prev = str(prev_text or '').strip()
    new = str(new_text or '').strip()
    if not prev or not new:
        return False
    prev_k = _script_kind(prev)
    new_k = _script_kind(new)
    if prev_k == 'he' and new_k == 'en' and not _HEBREW_LETTER_RE.search(new):
        return True
    if prev_k == 'en' and new_k == 'he' and not _LATIN_LETTER_RE.search(new):
        return True
    return False


def _keep_new_language_suffix(old_text: str, new_text: str) -> str:
    """Keep speech after a language switch; drop the phonetic rewrite of the old span."""
    new = _collapse_repeated_sentences(new_text)
    old_n = len(_transcript_tokens(old_text))
    new_toks = _transcript_tokens(new)
    new_n = len(new_toks)
    if not new or old_n <= 0:
        return new
    if new_n <= old_n:
        return ''
    preferred = min(new_n - 1, old_n + 1)
    drop_n = preferred
    for extra in range(0, 4):
        cand = min(new_n - 1, old_n + extra)
        rest0 = new_toks[cand].lower().strip('.,;:!?-') if cand < new_n else ''
        if rest0 in _NEW_LANG_STARTERS:
            drop_n = cand
            break
    return _drop_leading_tokens(new, drop_n)


def _is_transcribe_audio_timeout(err: Optional[BaseException]) -> bool:
    msg = str(err or '').lower()
    return 'timed out' in msg and 'no new audio' in msg


class _CollectingTranscriptHandler(TranscriptResultStreamHandler):
    """Accumulate AWS transcript events into a final string."""

    def __init__(
        self,
        transcript_result_stream,
        *,
        on_partial: Optional[Callable[[str], None]] = None,
        on_final: Optional[Callable[[str], None]] = None,
    ):
        super().__init__(transcript_result_stream)
        self._final_parts: List[str] = []
        self._partial_history: List[str] = []
        self._current_partial = ''
        self._on_partial = on_partial
        self._on_final = on_final
        self._event_count = 0
        self._results: dict = {}
        self._result_order: List[str] = []
        self._frozen_ids = set()
        self._result_langs: dict = {}
        self._result_starts: dict = {}
        self._result_ends: dict = {}
        self._rewrite_anchor: dict = {}
        self._fork_seq = 0

    def _frozen_text(self) -> str:
        parts = [
            str(self._results.get(rid) or '').strip()
            for rid in self._result_order
            if rid in self._frozen_ids and str(self._results.get(rid) or '').strip()
        ]
        return ' '.join(parts).strip()

    def _notify_live(self) -> None:
        if not self._on_partial:
            return
        text = self.full_transcript
        if not text:
            return
        try:
            self._on_partial(text)
        except Exception:
            logger.debug('partial callback failed', exc_info=True)

    def _notify_final(self) -> None:
        if not self._on_final:
            return
        text = self._frozen_text()
        if not text:
            return
        try:
            self._on_final(text)
        except Exception:
            logger.debug('final callback failed', exc_info=True)

    def _fork_previous_language(self, rid: str, prev_text: str, prev_lang: str) -> None:
        self._fork_seq += 1
        clone_id = f'{rid}__keep{self._fork_seq}'
        if rid in self._result_order:
            idx = self._result_order.index(rid)
            self._result_order.insert(idx, clone_id)
        else:
            self._result_order.append(clone_id)
        self._results[clone_id] = prev_text
        self._result_langs[clone_id] = prev_lang
        self._result_starts[clone_id] = self._result_starts.get(rid)
        self._result_ends[clone_id] = self._result_ends.get(rid)
        self._frozen_ids.add(clone_id)
        self._notify_final()

    def _overlapping_other_language_text(self, rid: str, start: Optional[float], new_text: str) -> str:
        if start is None:
            return ''
        new_k = _script_kind(new_text)
        if new_k not in ('he', 'en'):
            return ''
        for other in self._result_order:
            if other == rid:
                continue
            other_text = str(self._results.get(other) or '').strip()
            if not other_text:
                continue
            other_k = _script_kind(other_text)
            if other_k != ('he' if new_k == 'en' else 'en'):
                continue
            ost = self._result_starts.get(other)
            oet = self._result_ends.get(other)
            if ost is None:
                continue
            other_end = oet if oet is not None else (ost + 8.0)
            if start <= other_end + 0.2:
                return other_text
        return ''

    def ingest_aws_result(
        self,
        *,
        rid: str,
        text: str,
        is_partial: bool,
        language_code: str = '',
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
    ) -> None:
        """Apply one AWS Result. Frozen IDs never change; language flips keep the old script."""
        text = str(text or '').strip()
        if not text:
            return
        self._event_count += 1
        rid = str(rid or '').strip() or f'anon-{self._event_count}'
        if rid not in self._results and rid not in self._result_order:
            self._result_order.append(rid)
        if rid in self._frozen_ids:
            return
        if start_time is not None:
            self._result_starts[rid] = start_time
        if end_time is not None:
            self._result_ends[rid] = end_time

        prev = str(self._results.get(rid) or '').strip()
        prev_lang = str(self._result_langs.get(rid) or '')
        lang = str(language_code or '').strip()
        incoming = text

        if rid in self._rewrite_anchor:
            incoming = _keep_new_language_suffix(self._rewrite_anchor[rid], text)
        elif prev and _is_full_script_rewrite(prev, text):
            self._fork_previous_language(rid, prev, prev_lang)
            self._rewrite_anchor[rid] = prev
            incoming = _keep_new_language_suffix(prev, text)
            logger.info(
                'transcribe kept previous language span lang=%s→%s rid=%s',
                prev_lang or _script_kind(prev),
                lang or _script_kind(text),
                rid,
            )
        else:
            overlap_src = self._overlapping_other_language_text(rid, start_time, text)
            if overlap_src and _is_full_script_rewrite(overlap_src, text):
                self._rewrite_anchor[rid] = overlap_src
                incoming = _keep_new_language_suffix(overlap_src, text)
                logger.info(
                    'transcribe dropped overlapping re-decode rid=%s lang=%s',
                    rid,
                    lang or _script_kind(text),
                )

        cleaned = _strip_transcript_overlap(incoming, self._frozen_text())
        if lang:
            self._result_langs[rid] = lang
        elif prev_lang and rid not in self._result_langs:
            self._result_langs[rid] = prev_lang

        if is_partial:
            self._results[rid] = cleaned
            self._current_partial = cleaned
        else:
            if cleaned:
                self._results[rid] = cleaned
            elif rid in self._results and not self._results.get(rid):
                self._results[rid] = ''
            self._frozen_ids.add(rid)
            self._current_partial = ''
            self._final_parts = [
                str(self._results.get(i) or '').strip()
                for i in self._result_order
                if i in self._frozen_ids and str(self._results.get(i) or '').strip()
            ]
            self._notify_final()

    async def handle_transcript_event(self, transcript_event: TranscriptEvent):
        results = transcript_event.transcript.results
        for result in results:
            text = ''
            alts = result.alternatives or []
            for alt in alts:
                t = str(getattr(alt, 'transcript', '') or '').strip()
                if t:
                    text = t
                    break
            if not text:
                continue
            rid = str(getattr(result, 'result_id', '') or '').strip()
            self.ingest_aws_result(
                rid=rid,
                text=text,
                is_partial=bool(result.is_partial),
                language_code=str(getattr(result, 'language_code', '') or ''),
                start_time=getattr(result, 'start_time', None),
                end_time=getattr(result, 'end_time', None),
            )
            if self._event_count <= 3 or self._event_count % 10 == 0 or not result.is_partial:
                logger.info(
                    'AWS transcript event count=%d partial=%s lang=%s text_len=%d full_len=%d',
                    self._event_count,
                    bool(result.is_partial),
                    str(getattr(result, 'language_code', '') or '') or '-',
                    len(text),
                    len(self.full_transcript),
                )
            asyncio.get_running_loop().call_soon(self._notify_live)

    @property
    def full_transcript(self) -> str:
        parts: List[str] = []
        for rid in self._result_order:
            t = _collapse_repeated_sentences(str(self._results.get(rid) or '').strip())
            if not t:
                continue
            if parts and _norm_phrase(t) == _norm_phrase(parts[-1]):
                continue
            t = _strip_transcript_overlap(t, ' '.join(parts))
            if t:
                parts.append(t)
        return ' '.join(parts).strip()

    @property
    def partial_history(self) -> List[str]:
        return list(self._partial_history)


class AwsTranscribeStreamSession:
    """Bridge client PCM chunks → AWS Transcribe Streaming (async SDK in a worker thread)."""

    def __init__(
        self,
        *,
        region: Optional[str] = None,
        language_code: str = DEFAULT_LANGUAGE,
        sample_rate_hz: int = DEFAULT_SAMPLE_RATE,
        identify_multiple_languages: Optional[bool] = None,
        language_options: Optional[List[str]] = None,
        preferred_language: Optional[str] = None,
        on_partial: Optional[Callable[[str], None]] = None,
        on_final: Optional[Callable[[str], None]] = None,
        on_ready: Optional[Callable[[], None]] = None,
        on_error: Optional[Callable[[BaseException], None]] = None,
        on_finished: Optional[Callable[['AwsTranscribeStreamSession', str], None]] = None,
    ):
        self.session_id = uuid.uuid4().hex[:12]
        self._created_at = time.time()
        self.region = normalize_transcribe_region(region)
        self.language_code = language_code
        self.sample_rate_hz = int(sample_rate_hz or DEFAULT_SAMPLE_RATE)
        if identify_multiple_languages is None:
            identify_multiple_languages = medical_transcribe_identify_multiple_languages()
        self.identify_multiple_languages = bool(identify_multiple_languages)
        opts = list(language_options or []) if language_options else medical_transcribe_language_options()
        if self.identify_multiple_languages and len(opts) < 2:
            opts = list(DEFAULT_LANGUAGE_OPTIONS)
        self.language_options = opts
        self.preferred_language = (
            str(preferred_language or medical_transcribe_preferred_language()).strip()
            or DEFAULT_LANGUAGE
        )
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_ready = on_ready
        self.on_error = on_error
        self.on_finished = on_finished
        # Use a plain deque for cross-thread audio transfer.
        # deque.append / deque.popleft are GIL-atomic in CPython — no locks needed,
        # safe from any gevent greenlet or real OS thread without gevent interference.
        self._audio_deque: collections.deque = collections.deque()
        self._audio_deque_has_sentinel = False
        self._audio_deque_bytes = 0
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._handler: Optional[_CollectingTranscriptHandler] = None
        self._transcript = ''
        self._error: Optional[BaseException] = None
        self._ready_q = _REAL_QUEUE(maxsize=1)
        self._finished_q = _REAL_QUEUE(maxsize=1)
        self._closed = False
        self._chunks_queued = 0
        self._chunks_fed_to_aws = 0
        self._bytes_fed_to_aws = 0
        self._aws_accepted = False
        self._ended_max_duration = False
        self._feed_task: Optional[asyncio.Task] = None

    def _start_blocking(self, timeout_sec: float = 30.0) -> None:
        """Run only from an OS thread (ThreadPoolExecutor worker)."""
        if self._thread:
            return
        self._thread = True  # Marker only; low-level threads do not expose a joinable Thread object.
        _start_real_os_thread(self._thread_main, 'aws-transcribe-stream')
        t_wait = time.time()
        try:
            self._ready_q.get(timeout=timeout_sec)
        except _REAL_QUEUE_EMPTY:
            raise TimeoutError(f'AWS Transcribe stream did not start in time ({round(time.time() - t_wait, 3)}s)')
        if self._error:
            raise self._error
        logger.info('AWS Transcribe stream ready in %.3fs', time.time() - t_wait)

    def start(self, timeout_sec: float = 30.0) -> None:
        """Blocking start safe from HTTP handlers / health checks (not gevent WS greenlets)."""
        done_q = _REAL_QUEUE(maxsize=1)

        def _run() -> None:
            try:
                self._start_blocking(timeout_sec)
                done_q.put_nowait(None)
            except BaseException as e:
                try:
                    done_q.put_nowait(e)
                except _REAL_QUEUE_FULL:
                    pass

        _start_real_os_thread(_run, 'aws-transcribe-start-blocking')
        try:
            result = done_q.get(timeout=timeout_sec + 10)
        except _REAL_QUEUE_EMPTY:
            raise TimeoutError(f'AWS Transcribe stream did not start in time ({timeout_sec + 10:.1f}s)')
        if isinstance(result, BaseException):
            raise result

    def start_background(self) -> None:
        """Start the AWS asyncio worker; readiness is reported via on_ready callback."""
        if self._thread:
            return
        self._thread = True
        _start_real_os_thread(self._thread_main, 'aws-transcribe-stream')

    def _queue_audio(self, chunk: Optional[bytes]) -> None:
        """Enqueue PCM for the AWS asyncio worker (safe from gevent greenlets or OS threads).
        Uses a deque whose append/popleft are GIL-atomic in CPython — no locks required."""
        if chunk is None:
            if not self._audio_deque_has_sentinel:
                self._audio_deque_has_sentinel = True
                self._audio_deque.append(None)
            loop = self._loop
            if loop is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(lambda: None)
                except Exception:
                    pass
            return
        raw = bytes(chunk)
        self._chunks_queued += 1
        self._audio_deque.append(raw)
        self._audio_deque_bytes += len(raw)
        dropped = 0
        while self._audio_deque_bytes > _AUDIO_DEQUE_MAX_BYTES and self._audio_deque:
            oldest = self._audio_deque[0]
            if oldest is None:
                break
            self._audio_deque.popleft()
            self._audio_deque_bytes -= len(oldest)
            dropped += 1
        if dropped and (dropped == 1 or self._chunks_queued % 50 == 0):
            logger.warning(
                'transcribe audio deque overflow dropped=%d queued=%d bytes=%d',
                dropped,
                self._chunks_queued,
                self._audio_deque_bytes,
            )

    def feed_audio(self, chunk: bytes) -> None:
        if self._closed or not chunk:
            return
        self._queue_audio(bytes(chunk))

    def stop(self, timeout_sec: float = 120.0) -> str:
        if self._closed:
            return self.best_transcript
        self._closed = True
        try:
            self._queue_audio(None)
        except Exception as e:
            logger.warning('Failed to signal end-of-stream to AWS: %s', e)
        try:
            self._finished_q.get(timeout=timeout_sec)
        except _REAL_QUEUE_EMPTY:
            logger.warning(
                'AWS Transcribe stream stop timed out after %.1fs queued=%d chunks_fed=%d bytes_fed=%d transcript_len=%d',
                timeout_sec,
                self._chunks_queued,
                self._chunks_fed_to_aws,
                self._bytes_fed_to_aws,
                len(self._handler.full_transcript if self._handler else ''),
            )
        if self._error:
            if _is_transcribe_audio_timeout(self._error) and self.best_transcript:
                logger.warning(
                    'AWS Transcribe stream ended with audio timeout; preserving transcript (%d chars)',
                    len(self.best_transcript),
                )
                self._transcript = self.best_transcript
                return self._transcript
            raise self._error
        self._transcript = self.best_transcript
        return self._transcript

    @property
    def best_transcript(self) -> str:
        if self._transcript:
            return self._transcript
        if self._handler:
            text = self._handler.full_transcript
            if text:
                return text
            history = self._handler.partial_history
            if history:
                return str(history[-1] or '').strip()
        return ''

    @property
    def partial_history(self) -> List[str]:
        if self._handler:
            return self._handler.partial_history
        return []

    def _thread_main(self) -> None:
        # Build a genuine asyncio SelectorEventLoop using the original pre-gevent selector.
        # asyncio.new_event_loop() returns a GeventSelectorEventLoop in gevent ≥21 which
        # must run on the gevent hub — calling it from an OS thread deadlocks on I/O awaits.
        try:
            self._loop = asyncio.SelectorEventLoop(_REAL_SELECTOR_CLASS())
            logger.info('transcribe asyncio loop=%s selector=%s', type(self._loop).__name__, _REAL_SELECTOR_CLASS.__name__)
        except Exception:
            self._loop = asyncio.new_event_loop()
            logger.warning('transcribe asyncio loop fallback %s', type(self._loop).__name__)
        asyncio.set_event_loop(self._loop)
        end_reason = 'ended'
        try:
            self._transcript = self._loop.run_until_complete(self._async_run())
            if self._ended_max_duration:
                end_reason = 'max_duration'
            elif self._closed:
                end_reason = 'stopped'
        except BaseException as e:
            if _is_transcribe_audio_timeout(e) and self.best_transcript:
                logger.warning(
                    'AWS Transcribe stream audio timeout with transcript preserved (%d chars)',
                    len(self.best_transcript),
                )
                self._transcript = self.best_transcript
                end_reason = 'audio_timeout'
            elif _is_transcribe_audio_timeout(e):
                end_reason = 'audio_timeout'
            else:
                self._error = e
                end_reason = 'error'
                logger.exception('AWS Transcribe streaming session failed')
                if not self._aws_accepted and self.on_error:
                    try:
                        self.on_error(e)
                    except Exception:
                        logger.debug('AWS Transcribe on_error callback failed', exc_info=True)
        finally:
            if self._aws_accepted:
                _mark_transcribe_inactive(self, 'thread_finished')
            finished_cb = self.on_finished
            if finished_cb:
                def _notify_finished() -> None:
                    try:
                        finished_cb(self, end_reason)
                    except Exception:
                        logger.debug('AWS Transcribe on_finished callback failed', exc_info=True)
                _run_on_hub(_notify_finished)
            try:
                self._ready_q.put_nowait(True)
            except _REAL_QUEUE_FULL:
                pass
            try:
                self._finished_q.put_nowait(True)
            except _REAL_QUEUE_FULL:
                pass
            try:
                pending = [t for t in asyncio.all_tasks(self._loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            try:
                self._loop.close()
            except Exception:
                pass
            try:
                asyncio.set_event_loop(None)
            except Exception:
                pass

    async def _async_run(self) -> str:
        client = TranscribeStreamingClient(region=self.region)
        stabilize = medical_transcribe_partial_results_stabilization()
        stability = medical_transcribe_partial_results_stability() if stabilize else None
        stream_kwargs = {
            'media_sample_rate_hz': self.sample_rate_hz,
            'media_encoding': 'pcm',
        }
        if stabilize:
            stream_kwargs['enable_partial_results_stabilization'] = True
            stream_kwargs['partial_results_stability'] = stability
        if self.identify_multiple_languages:
            # Must omit language_code; AWS picks per segment from LanguageOptions.
            logger.info(
                'AWS Transcribe stream connecting region=%s identify_multiple_languages=True '
                'language_options=%s preferred_language=omitted '
                'partial_stabilize=%s stability=%s',
                self.region,
                ','.join(self.language_options),
                stabilize,
                stability,
            )
            stream = await client.start_stream_transcription(
                language_code=None,  # type: ignore[arg-type]
                identify_multiple_languages=True,
                language_options=list(self.language_options),
                **stream_kwargs,
            )
        else:
            logger.info(
                'AWS Transcribe stream connecting region=%s lang=%s '
                'partial_stabilize=%s stability=%s',
                self.region,
                self.language_code,
                stabilize,
                stability,
            )
            stream = await client.start_stream_transcription(
                language_code=self.language_code,
                **stream_kwargs,
            )
        logger.info('AWS Transcribe stream accepted by AWS')
        self._aws_accepted = True
        _mark_transcribe_active(self)
        try:
            self._ready_q.put_nowait(True)
        except _REAL_QUEUE_FULL:
            pass
        self._handler = _CollectingTranscriptHandler(
            stream.output_stream,
            on_partial=self.on_partial,
            on_final=self.on_final,
        )

        async def _feed_aws() -> None:
            # Poll the lock-free deque from this asyncio worker thread.
            # deque.popleft() is GIL-atomic: no gevent lock involvement.
            logger.info('transcribe AWS feed loop started session=%s', self.session_id)
            max_frame = _aws_max_audio_event_bytes(self.sample_rate_hz)
            last_aws_send = time.monotonic()
            while True:
                drained = 0
                while self._audio_deque:
                    try:
                        chunk = self._audio_deque.popleft()
                    except IndexError:
                        break
                    drained += 1
                    if chunk is None:
                        logger.info('transcribe end-of-stream marker reached fed=%d', self._chunks_fed_to_aws)
                        await stream.input_stream.end_stream()
                        return
                    self._audio_deque_bytes = max(0, self._audio_deque_bytes - len(chunk))
                    # Split Socket.IO polling batches / silence keepalive into AWS-safe frames.
                    for frame in _iter_aws_audio_frames(chunk, max_frame):
                        await stream.input_stream.send_audio_event(audio_chunk=frame)
                        self._chunks_fed_to_aws += 1
                        self._bytes_fed_to_aws += len(frame)
                        if self._chunks_fed_to_aws == 1:
                            logger.info(
                                'transcribe first chunk fed to AWS (%d bytes; source=%d max_frame=%d)',
                                len(frame),
                                len(chunk),
                                max_frame,
                            )
                        elif self._chunks_fed_to_aws % 50 == 0:
                            logger.info(
                                'transcribe chunks fed to AWS: %d queued=%d bytes_fed=%d',
                                self._chunks_fed_to_aws,
                                self._chunks_queued,
                                self._bytes_fed_to_aws,
                            )
                        # Yield to handle_events() on this loop (partials).
                        await asyncio.sleep(0)
                        # asyncio.sleep(0) does not drop the GIL. Socket.IO polling
                        # runs on the main gevent thread and starves until we do.
                        # A tiny real sleep every other frame (~200ms of audio) lets
                        # gunicorn finish POSTs. Do not sleep on every frame and do
                        # not skip asyncio.sleep(0) — that combo froze partials.
                        if self._chunks_fed_to_aws % 2 == 0:
                            _REAL_SLEEP(0.003)
                        last_aws_send = time.monotonic()
                if not drained:
                    # AWS closes the stream after ~15s with no AudioEvents.
                    # Socket.IO polling can stall that long while this loop is idle;
                    # send a short silence frame so the session stays up and the
                    # client does not see park → resume (a pause in the transcript).
                    if (time.monotonic() - last_aws_send) >= 8.0:
                        n_samples = max(160, min(max_frame // 2, int(self.sample_rate_hz * 0.1)))
                        await stream.input_stream.send_audio_event(
                            audio_chunk=b'\x00\x00' * n_samples,
                        )
                        last_aws_send = time.monotonic()
                        logger.info(
                            'transcribe feed-loop silence keepalive session=%s',
                            self.session_id,
                        )
                    await asyncio.sleep(0.05)

        # Call on_ready directly — it schedules the Socket.IO 'ready' emit via
        # _run_on_hub (thread-safe hop onto the main gevent hub).
        if self.on_ready:
            try:
                self.on_ready()
            except Exception:
                logger.debug('AWS Transcribe on_ready callback failed', exc_info=True)

        feed_task = asyncio.create_task(_feed_aws())
        self._feed_task = feed_task

        async def _max_session_guard() -> None:
            await asyncio.sleep(_transcribe_max_session_sec())
            if self._closed:
                return
            self._ended_max_duration = True
            self._closed = True
            logger.warning(
                'AWS Transcribe stream max duration reached session=%s chunks_fed=%d bytes_fed=%d',
                self.session_id,
                self._chunks_fed_to_aws,
                self._bytes_fed_to_aws,
            )
            self._queue_audio(None)

        guard_task = asyncio.create_task(_max_session_guard())
        try:
            await asyncio.gather(feed_task, self._handler.handle_events())
        finally:
            guard_task.cancel()
            if not feed_task.done():
                feed_task.cancel()
                try:
                    await feed_task
                except (asyncio.CancelledError, Exception):
                    pass
            self._feed_task = None
        logger.info(
            'AWS Transcribe stream finished queued=%d fed=%d bytes_fed=%d transcript_len=%d',
            self._chunks_queued,
            self._chunks_fed_to_aws,
            self._bytes_fed_to_aws,
            len(self._handler.full_transcript if self._handler else ''),
        )
        return self._handler.full_transcript


def _ws_send_json(ws, payload: dict) -> None:
    ws.send(json.dumps(payload, ensure_ascii=False))


def _hub_schedule(callback, *args) -> bool:
    """Schedule callback on the main gevent hub from any OS thread.

    Returns True if the callback was queued on the hub. False means the caller
    should invoke it directly (no hub, or the loop API is missing).
    """
    try:
        hub = _MAIN_GEVENT_HUB
        loop = getattr(hub, 'loop', None) if hub is not None else None
        if loop is None:
            return False
        # gevent documents run_callback() as hub-thread only. From the AWS OS
        # thread it can drop or delay the wakeup — the GET then sits until ping.
        schedule = getattr(loop, 'run_callback_threadsafe', None) or getattr(loop, 'run_callback', None)
        if schedule is None:
            return False
        schedule(callback, *args)
        return True
    except Exception:
        return False


def _ws_send_json_from_hub(ws, payload: dict) -> None:
    """Send on the main gevent hub (safe after ThreadPoolExecutor / AWS threads)."""
    if _hub_schedule(_ws_send_json, ws, payload):
        return
    _ws_send_json(ws, payload)


def _parse_start_config(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    action = str(data.get('action') or '').strip().lower()
    if action and action not in ('start', 'config'):
        return {}
    return data


def _coerce_audio_chunk(data) -> Optional[bytes]:
    """Normalize Socket.IO / WebSocket binary payloads to raw PCM bytes."""
    if data is None:
        return None
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    if isinstance(data, list):
        try:
            return bytes(data)
        except (TypeError, ValueError):
            return None
    if isinstance(data, str):
        # Socket.IO polling often base64-encodes binary as a string.
        text = data.strip()
        if not text:
            return None
        try:
            import base64
            import binascii
            padded = text + ('=' * ((4 - (len(text) % 4)) % 4))
            decoded = base64.b64decode(padded, validate=False)
            if decoded and len(decoded) >= 2:
                return decoded
        except (ValueError, binascii.Error, TypeError):
            return None
        return None
    if isinstance(data, dict):
        for key in ('data', 'buffer', 'audio', 'chunk'):
            val = data.get(key)
            if val is None:
                continue
            coerced = _coerce_audio_chunk(val)
            if coerced:
                return coerced
    return None


def _run_on_hub(callback) -> None:
    """Schedule callback on the main gevent hub (safe from asyncio OS threads).

    Use run_callback_threadsafe() so the hub is woken from another OS thread.
    gevent.spawn() must NOT be used here: get_hub() is thread-local and from an
    asyncio OS thread it returns a per-thread mini-hub that is never started.
    """
    if _hub_schedule(callback):
        return
    callback()


def _yield_hub() -> None:
    """Let the Socket.IO polling GET / ping greenlet run.

    Audio POSTs can occupy the gevent hub in a tight loop. Without a yield the
    long-poll never completes, Engine.IO deletes the sid after ping_timeout,
    and the GET returns HTTP 400 Invalid session.
    """
    try:
        import gevent
        gevent.sleep(0)
    except Exception:
        pass


def final_phrase_delta(previous: str, frozen: str) -> str:
    """New finalized words only. A rewrite of earlier text returns ''."""
    prev = str(previous or '').strip()
    current = str(frozen or '').strip()
    if not current or current == prev:
        return ''
    if prev and not current.startswith(prev):
        return ''
    delta = current[len(prev):].strip()
    if not delta:
        return ''
    if not delta[-1].isspace():
        delta += ' '
    return delta


class TranscribeStreamBridge:
    """Shared orchestration for one live transcribe client (WS or Socket.IO)."""

    def __init__(
        self,
        send_json: Callable[[dict], None],
        on_fatal: Optional[Callable[[], None]] = None,
        send_watch: Optional[Callable[[dict], None]] = None,
    ):
        self._send = send_json
        self._on_fatal = on_fatal
        self._send_watch = send_watch
        self._session_frozen = ''
        self._alive = True
        self.region = transcribe_stream_region()
        self.language_code = DEFAULT_LANGUAGE
        self.sample_rate_hz = DEFAULT_SAMPLE_RATE
        self.identify_multiple_languages = medical_transcribe_identify_multiple_languages()
        self.language_options = medical_transcribe_language_options()
        self.preferred_language = medical_transcribe_preferred_language()
        self.session: Optional[AwsTranscribeStreamSession] = None
        self.audio_pending: List[bytes] = []
        self.session_live = False
        self.start_lock = _REAL_LOCK()
        self.start_scheduled = False
        self._logged_first_partial = False
        self._audio_chunks_received = 0
        self._last_audio_rms = 0
        self._last_audio_peak = 0
        self._committed_segments: List[str] = []
        self._combined_partials: List[str] = []
        self._aws_session_count = 0
        self._rollover_lock = _REAL_LOCK()
        self._ever_ready = False
        self._last_client_audio_at = 0.0
        self._rollover_count = 0
        self._silence_keepalive_used = False
        self._keepalive_stop: Optional[threading.Event] = None
        self._keepalive_thread: Optional[threading.Thread] = None
        self._last_partial_text = ''
        self._last_partial_push_at = 0.0
        self._last_partial_push_text = ''
        self._push_lock = _REAL_LOCK()
        self._start_fail_count = 0

    def _should_push_partial(self, text: str) -> bool:
        """Wake the Socket.IO GET only when the client is not POSTing audio.

        Live speech already gets the transcript on the audio POST ack. Emitting
        during that window overlaps polls and Engine.IO drops the sid
        (HTTP 400 Invalid session).
        """
        combined = str(text or '').strip()
        if not combined:
            return False
        if self._client_audio_idle_sec() < 1.0:
            return False
        now = time.monotonic()
        with self._push_lock:
            last_at = float(self._last_partial_push_at or 0.0)
            if combined == self._last_partial_push_text and (now - last_at) < 1.0:
                return False
            if (now - last_at) < 0.4:
                return False
            self._last_partial_push_at = now
            self._last_partial_push_text = combined
            return True

    def latest_audio_ack(self) -> Optional[dict]:
        """Latest transcript for the audio POST ack (polling GET may sit idle ~15s)."""
        current = ''
        sess = self.session
        if sess is not None:
            current = str(getattr(sess, 'best_transcript', '') or '')
        text = self._combined_transcript(current)
        if not text:
            text = str(self._last_partial_text or '')
        if not text:
            return None
        return {'type': 'partial', 'text': text, 'via': 'ack'}

    def _combined_transcript(self, current_session_text: str = '') -> str:
        parts = list(self._committed_segments)
        current = _strip_transcript_overlap(
            str(current_session_text or '').strip(),
            ' '.join(p.strip() for p in parts if p.strip()),
        )
        if current:
            parts.append(current)
        return ' '.join(p.strip() for p in parts if p.strip()).strip()

    def _commit_session_transcript(self, session: Optional['AwsTranscribeStreamSession']) -> None:
        if not session:
            return
        text = str(session.best_transcript or '').strip()
        if not text:
            return
        text = _strip_transcript_overlap(
            text,
            ' '.join(p.strip() for p in self._committed_segments if p.strip()),
        )
        if not text:
            return
        if self._committed_segments and _norm_phrase(self._committed_segments[-1]) == _norm_phrase(text):
            return
        self._committed_segments.append(text)

    def _client_audio_idle_sec(self) -> float:
        if self._last_client_audio_at <= 0:
            return float('inf')
        return max(0.0, time.time() - self._last_client_audio_at)

    def _silence_keepalive_enabled(self) -> bool:
        return _env_truthy('MEDICAL_TRANSCRIBE_SILENCE_KEEPALIVE', True)

    def _silence_keepalive_idle_sec(self) -> float:
        try:
            return max(
                5.0,
                float(os.environ.get('MEDICAL_TRANSCRIBE_SILENCE_KEEPALIVE_IDLE_SEC', '8') or 8),
            )
        except (TypeError, ValueError):
            return 8.0

    def _stop_silence_keepalive_watchdog(self) -> None:
        stop = self._keepalive_stop
        if stop is not None:
            stop.set()
        self._keepalive_stop = None
        self._keepalive_thread = None

    def _feed_silence_keepalive_once(self) -> bool:
        """Extend AWS once during a thinking pause; never update client-idle clock."""
        if self._silence_keepalive_used or not self.session_live:
            return False
        # Do not burn keepalive before any client PCM arrived (polling can lag after restart).
        if self._last_client_audio_at <= 0:
            return False
        sess = self.session
        if not sess or getattr(sess, '_closed', False):
            return False
        idle = self._client_audio_idle_sec()
        rate = max(8000, int(self.sample_rate_hz or DEFAULT_SAMPLE_RATE))
        # ~1s of PCM16 silence — enough to reset AWS "no new audio" timer once.
        chunk = b'\x00\x00' * rate
        try:
            sess.feed_audio(chunk)
        except Exception:
            logger.debug('transcribe silence keepalive feed failed', exc_info=True)
            return False
        self._silence_keepalive_used = True
        logger.info(
            'transcribe silence keepalive sent once (client idle=%.1fs); '
            'next idle timeout will park AWS',
            idle if idle != float('inf') else -1,
        )
        return True

    def _start_silence_keepalive_watchdog(self) -> None:
        """One-shot silence inject ~12s after last client audio; then let AWS die (~30s total)."""
        self._stop_silence_keepalive_watchdog()
        self._silence_keepalive_used = False
        if not self._silence_keepalive_enabled():
            return
        stop = _REAL_EVENT()
        self._keepalive_stop = stop

        def _loop() -> None:
            idle_need = self._silence_keepalive_idle_sec()
            while not stop.wait(1.0):
                if not self._alive:
                    return
                if not self.session_live or self._silence_keepalive_used:
                    continue
                if self._last_client_audio_at <= 0:
                    continue
                idle = self._client_audio_idle_sec()
                if idle < idle_need:
                    continue
                self._feed_silence_keepalive_once()

        # Real OS thread: a gevent greenlet would freeze during the same hub stall
        # that delays handle_audio, so silence would never reach AWS.
        self._keepalive_thread = True
        _start_real_os_thread(_loop, 'transcribe-silence-keepalive')

    def _should_rollover_after_audio_timeout(self) -> bool:
        if not self._alive:
            return False
        pending_audio = bool(self.audio_pending)
        idle_sec = self._client_audio_idle_sec()
        max_rollovers = max(1, int(os.environ.get('MEDICAL_TRANSCRIBE_MAX_ROLLOVERS', '8') or 8))
        idle_limit = max(2.0, float(os.environ.get('MEDICAL_TRANSCRIBE_ROLLOVER_IDLE_SEC', '45') or 45))
        if self._rollover_count >= max_rollovers:
            logger.warning(
                'transcribe rollover suppressed: max replacements reached (%d) idle=%.1fs pending_audio=%d',
                max_rollovers,
                idle_sec if idle_sec != float('inf') else -1,
                len(self.audio_pending),
            )
            return False
        if pending_audio:
            return True
        if idle_sec <= idle_limit:
            return True
        logger.info(
            'transcribe rollover skipped: client audio idle=%.1fs pending_audio=%d committed_len=%d',
            idle_sec if idle_sec != float('inf') else -1,
            len(self.audio_pending),
            len(self._combined_transcript('')),
        )
        return False

    def _park_dead_session(self, reason: str) -> None:
        """AWS died while the client is idle (user pause). Next audio chunk starts a new session."""
        old = None
        with self._rollover_lock:
            self._stop_silence_keepalive_watchdog()
            self.session_live = False
            with self.start_lock:
                self.start_scheduled = False
            old = self.session
            self.session = None
            logger.info(
                'transcribe parked after %s while client idle; next audio will start a new aws session (committed_len=%d)',
                reason,
                len(self._combined_transcript('')),
            )
        self._emit({
            'type': 'parked',
            'reason': str(reason or 'audio_timeout'),
            'committed_len': len(self._combined_transcript('')),
        })
        if old and not getattr(old, '_closed', False):
            try:
                old._queue_audio(None)
            except Exception:
                logger.debug('transcribe park end-marker failed', exc_info=True)

    def handle_client_pause(self) -> None:
        """Park AWS from the Socket.IO hub so the waiting GET is flushed immediately."""
        current = ''
        sess = self.session
        if sess is not None:
            current = str(getattr(sess, 'best_transcript', '') or '')
        heard = self._combined_transcript(current) or str(self._last_partial_text or '')
        if heard:
            self._on_frozen(heard)
        if self.session_live or self.session is not None:
            self._park_dead_session('client_pause')
            return
        self._emit({'type': 'paused'})

    def _roll_over_session(self, reason: str) -> None:
        if not self._alive:
            return
        if reason == 'audio_timeout' and not self._should_rollover_after_audio_timeout():
            self._park_dead_session(reason)
            return
        max_rollovers = max(1, int(os.environ.get('MEDICAL_TRANSCRIBE_MAX_ROLLOVERS', '8') or 8))
        if self._rollover_count >= max_rollovers:
            logger.warning(
                'transcribe rollover suppressed after %s: max replacements reached (%d)',
                reason,
                max_rollovers,
            )
            self._park_dead_session(reason)
            return
        with self._rollover_lock:
            self._stop_silence_keepalive_watchdog()
            self.session_live = False
            with self.start_lock:
                self.start_scheduled = False
            self.session = self._make_session()
            self._session_frozen = ''
            self._rollover_count += 1
            logger.info(
                'transcribe starting replacement aws session #%d after %s (committed_len=%d pending_audio=%d idle=%.1fs)',
                self._aws_session_count,
                reason,
                len(self._combined_transcript('')),
                len(self.audio_pending),
                self._client_audio_idle_sec() if self._last_client_audio_at else -1,
            )
            self._emit({
                'type': 'resuming',
                'engine': 'aws',
                'reason': str(reason or 'rollover'),
                'language_code': self.language_code,
                'sample_rate_hz': self.sample_rate_hz,
                'region': self.region,
            })
            self._schedule_session_start()

    def close(self) -> None:
        self._alive = False
        self._stop_silence_keepalive_watchdog()
        sess = self.session
        if sess and not sess._closed:
            try:
                sess._queue_audio(None)
            except Exception:
                logger.debug('transcribe bridge close end-marker failed', exc_info=True)

    def _emit(self, payload: dict) -> None:
        if not self._alive:
            return
        self._send(payload)

    def send_connected(self) -> None:
        self._emit({'type': 'connected', 'engine': 'aws_transcribe_stream'})

    def _on_partial(self, text: str) -> None:
        try:
            combined = self._combined_transcript(text)
            if not combined:
                return
            if not getattr(self, '_logged_first_partial', False):
                self._logged_first_partial = True
                logger.info('transcribe first partial (%d chars)', len(combined))
            self._combined_partials.append(combined)
            self._last_partial_text = combined
            if self._should_push_partial(combined):
                self._emit({'type': 'partial', 'text': combined})
        except Exception:
            logger.debug('Failed to send partial transcript to client', exc_info=True)

    def _on_frozen(self, frozen: str) -> None:
        """Emit only the newly frozen phrase. Partials stay on the browser ack path."""
        phrase = final_phrase_delta(self._session_frozen, frozen)
        frozen_text = str(frozen or '').strip()
        if frozen_text and (not self._session_frozen or frozen_text.startswith(self._session_frozen.strip())):
            self._session_frozen = frozen_text
        if not phrase or not self._send_watch:
            return
        self._send_watch({
            'type': 'final',
            'text': phrase,
            'transcript': frozen_text,
        })

    def _on_session_finished(self, session: 'AwsTranscribeStreamSession', reason: str) -> None:
        if not self._alive:
            return
        if session is not self.session:
            return
        if reason in ('audio_timeout', 'max_duration', 'error'):
            self._commit_session_transcript(session)
            logger.info(
                'transcribe aws session ended (%s); transparent rollover for client (committed_len=%d)',
                reason,
                len(self._combined_transcript('')),
            )
            self._roll_over_session(reason)
            return

    def _flush_pending_audio(self) -> None:
        if not self.session or not self.session_live:
            return
        for chunk in self.audio_pending:
            try:
                self.session.feed_audio(chunk)
            except Exception as e:
                logger.warning('Failed to feed buffered audio to AWS: %s', e)
                break
        self.audio_pending.clear()

    def _on_session_ready(self) -> None:
        if not self.session:
            return
        was_live = self.session_live
        self.session_live = True
        self._start_fail_count = 0
        if not self._ever_ready:
            self._ever_ready = True
            self._emit({
                'type': 'ready',
                'language_code': self.session.language_code,
                'sample_rate_hz': self.session.sample_rate_hz,
                'region': self.session.region,
            })
            logger.info('transcribe aws ready region=%s (from aws thread)', self.session.region)
        elif not was_live:
            logger.info(
                'transcribe aws rollover ready session=%s (#%d)',
                self.session.session_id,
                self._aws_session_count,
            )
            self._emit({
                'type': 'ready',
                'language_code': self.session.language_code,
                'sample_rate_hz': self.session.sample_rate_hz,
                'region': self.session.region,
                'resumed': True,
            })
        self._start_silence_keepalive_watchdog()
        self._flush_pending_audio()

    def _on_session_error(self, err: BaseException) -> None:
        logger.error(
            'AWS Transcribe stream start failed',
            exc_info=(type(err), err, err.__traceback__),
        )
        if not self._alive:
            return
        # Keep the Socket.IO bridge. Dropping it here leaves the browser
        # connected and sending audio POSTs that are silently discarded.
        sess = self.session
        if sess is not None and getattr(sess, '_loop', None) is not None:
            # _thread_main will notify on_finished('error') and roll over.
            return
        self._start_fail_count += 1
        max_fails = max(1, int(os.environ.get('MEDICAL_TRANSCRIBE_MAX_START_FAILURES', '3') or 3))
        if self._start_fail_count >= max_fails:
            self._emit({
                'type': 'error',
                'error': str(err)[:500],
                'region': getattr(self.session, 'region', self.region),
            })
            with self.start_lock:
                self.start_scheduled = False
            if self.session is sess:
                self.session_live = False
                self.session = None
            return
        self._roll_over_session('start_error')

    def _begin_session_in_os_thread(self) -> None:
        if not self.session:
            return
        try:
            self.session.start_background()
        except BaseException as e:
            self._on_session_error(e)

    def _schedule_session_start(self) -> None:
        with self.start_lock:
            if self.start_scheduled:
                return
            self.start_scheduled = True
        _start_real_os_thread(self._begin_session_in_os_thread, 'aws-transcribe-start')

    def _make_session(self) -> AwsTranscribeStreamSession:
        self._aws_session_count += 1
        return AwsTranscribeStreamSession(
            region=self.region,
            language_code=self.language_code,
            sample_rate_hz=self.sample_rate_hz,
            identify_multiple_languages=self.identify_multiple_languages,
            language_options=list(self.language_options),
            preferred_language=self.preferred_language,
            on_partial=self._on_partial,
            on_final=self._on_frozen,
            on_ready=self._on_session_ready,
            on_error=self._on_session_error,
            on_finished=self._on_session_finished,
        )

    def handle_start_config(self, cfg: dict) -> None:
        if not isinstance(cfg, dict):
            return
        action = str(cfg.get('action') or 'start').strip().lower()
        if action not in ('start', 'config'):
            return
        self.language_code = str(cfg.get('language_code') or self.language_code).strip() or self.language_code
        self.sample_rate_hz = int(cfg.get('sample_rate_hz') or self.sample_rate_hz)
        self.region = normalize_transcribe_region(cfg.get('region') or self.region)
        if 'identify_multiple_languages' in cfg:
            self.identify_multiple_languages = bool(cfg.get('identify_multiple_languages'))
        elif 'identifyMultipleLanguages' in cfg:
            self.identify_multiple_languages = bool(cfg.get('identifyMultipleLanguages'))
        raw_opts = cfg.get('language_options') or cfg.get('languageOptions')
        if isinstance(raw_opts, str):
            raw_opts = [p.strip() for p in raw_opts.split(',') if p.strip()]
        if isinstance(raw_opts, (list, tuple)) and len(raw_opts) >= 2:
            self.language_options = [str(x).strip() for x in raw_opts if str(x).strip()]
        pref = cfg.get('preferred_language') or cfg.get('preferredLanguage')
        if pref:
            self.preferred_language = str(pref).strip() or self.preferred_language
        elif self.language_code:
            self.preferred_language = self.language_code
        committed = str(
            cfg.get('committed_transcript')
            or cfg.get('transcript_prefix')
            or cfg.get('transcriptPrefix')
            or ''
        ).strip()
        if committed:
            self._committed_segments = [committed]
            logger.info('transcribe seeded committed_len=%d', len(committed))
        if self.session is None:
            logger.info(
                'transcribe start action lang=%s multi=%s options=%s preferred=%s rate=%s region=%s',
                self.language_code,
                self.identify_multiple_languages,
                ','.join(self.language_options),
                self.preferred_language,
                self.sample_rate_hz,
                self.region,
            )
            self._emit({
                'type': 'starting' if not self._ever_ready else 'resuming',
                'engine': 'aws',
                'language_code': self.language_code,
                'identify_multiple_languages': self.identify_multiple_languages,
                'language_options': list(self.language_options),
                'preferred_language': self.preferred_language,
                'sample_rate_hz': self.sample_rate_hz,
                'region': self.region,
            })
            self.session = self._make_session()
            self._session_frozen = ''
            self._schedule_session_start()

    def handle_audio(self, chunk: bytes) -> None:
        if not chunk or not self._alive:
            return
        self._last_client_audio_at = time.time()
        # Real speech resets one-shot keepalive so the next thinking pause can extend once.
        self._silence_keepalive_used = False
        self._audio_chunks_received += 1
        log_levels = self._audio_chunks_received == 1 or self._audio_chunks_received % 10 == 0
        if log_levels:
            rms, peak = _pcm16_level(chunk)
            self._last_audio_rms = rms
            self._last_audio_peak = peak
        else:
            rms, peak = self._last_audio_rms, self._last_audio_peak
        if self._audio_chunks_received == 1:
            logger.info(
                'transcribe first audio chunk (%d bytes rms=%d peak=%d)',
                len(chunk),
                rms,
                peak,
            )
        elif self._audio_chunks_received % 10 == 0:
            logger.info(
                'transcribe audio chunks received: %d rms=%d peak=%d',
                self._audio_chunks_received,
                rms,
                peak,
            )
        if self.session is None:
            self.session = self._make_session()
            self._session_frozen = ''
            self._emit({
                'type': 'resuming' if self._ever_ready else 'starting',
                'language_code': self.language_code,
                'sample_rate_hz': self.sample_rate_hz,
                'region': self.region,
            })
            self._schedule_session_start()
        if self.session_live:
            self.session.feed_audio(chunk)
        else:
            self.audio_pending.append(chunk)
            if len(self.audio_pending) > _AUDIO_PENDING_MAX_CHUNKS:
                overflow = len(self.audio_pending) - _AUDIO_PENDING_MAX_CHUNKS
                del self.audio_pending[:overflow]

    def finish(self, stop_timeout_sec: float = 8.0) -> dict:
        """Return the live transcript immediately; drain AWS session in the background."""
        self.close()
        sess = self.session
        if sess:
            self._commit_session_transcript(sess)
            transcript = self._combined_transcript(sess.best_transcript or '')
            language_code = sess.language_code
            sample_rate_hz = sess.sample_rate_hz
            partials = list(self._combined_partials) if self._combined_partials else list(sess.partial_history or [])
        else:
            # Parked after AWS audio timeout (user pause): committed text stays on the bridge.
            transcript = self._combined_transcript('')
            language_code = self.language_code
            sample_rate_hz = self.sample_rate_hz
            partials = list(self._combined_partials)
        if not transcript and partials:
            transcript = str(partials[-1] or '').strip()
        result_payload = {
            'type': 'transcript',
            'transcript': transcript,
            'partials': partials,
            'language_code': language_code,
            'sample_rate_hz': sample_rate_hz,
            'error': None,
        }
        logger.info(
            'transcribe finish fast path transcript_len=%d partials=%d fed=%d parked=%s (aws drain async)',
            len(transcript or ''),
            len(partials),
            getattr(sess, '_chunks_fed_to_aws', 0) if sess else 0,
            sess is None,
        )
        if not sess:
            return result_payload

        def _drain_aws() -> None:
            try:
                final_tx = sess.stop(timeout_sec=stop_timeout_sec)
                if final_tx and len(final_tx) > len(transcript or ''):
                    logger.info(
                        'transcribe async stop longer transcript (%d -> %d chars)',
                        len(transcript or ''),
                        len(final_tx),
                    )
            except BaseException as e:
                if _is_transcribe_audio_timeout(e) and sess.best_transcript:
                    logger.debug('transcribe async stop audio timeout (ignored)')
                elif isinstance(e, TimeoutError):
                    logger.debug('transcribe async stop timed out after %.1fs', stop_timeout_sec)
                else:
                    logger.debug('transcribe async stop: %s', e)

        # Use real OS thread: monkey-patched threading.Thread is a greenlet and
        # sess.stop() can block the Socket.IO hub long enough that the client never
        # sees the fast-path transcript emit (looks like a ~12s save freeze).
        _REAL_THREAD(target=_drain_aws, name='aws-transcribe-drain', daemon=True).start()
        return result_payload


def _medical_live_glossary_text(text) -> str:
    raw = str(text or '')
    if not raw:
        return raw
    try:
        from siteapp import _apply_medical_term_glossary
        return _apply_medical_term_glossary(raw)
    except Exception:
        logger.debug('medical live glossary failed', exc_info=True)
        return raw


def _medical_live_glossary_payload(payload):
    """Correct live medical ASR spellings before the browser shows the partial."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    for key in ('text', 'transcript', 'speaker_text', 'speaker_transcript'):
        if out.get(key):
            out[key] = _medical_live_glossary_text(out.get(key))
    partials = out.get('partials')
    if isinstance(partials, list):
        out['partials'] = [_medical_live_glossary_text(item) for item in partials]
    return out


_SOCKETIO_BRIDGES: dict = {}
_SOCKETIO_SESSION_OWNERS: dict = {}
_TOKENLESS_AUDIO_POST_COUNT = 0
_TOKENLESS_AUDIO_POST_LOCK = threading.Lock()
_TOKENLESS_AUDIO_LOG_EVERY = 50


def medical_transcribe_audio_require_auth() -> bool:
    """Enforce Authorization on live audio POSTs. Default off for old clients."""
    return _env_truthy('MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH', False)


def tokenless_audio_post_count() -> int:
    with _TOKENLESS_AUDIO_POST_LOCK:
        return int(_TOKENLESS_AUDIO_POST_COUNT)


def reset_tokenless_audio_post_count_for_tests() -> None:
    global _TOKENLESS_AUDIO_POST_COUNT
    with _TOKENLESS_AUDIO_POST_LOCK:
        _TOKENLESS_AUDIO_POST_COUNT = 0


def _note_tokenless_audio_post(sid: str) -> int:
    """Count a live audio POST that arrived with no Bearer token. Never logs audio."""
    global _TOKENLESS_AUDIO_POST_COUNT
    with _TOKENLESS_AUDIO_POST_LOCK:
        _TOKENLESS_AUDIO_POST_COUNT += 1
        count = int(_TOKENLESS_AUDIO_POST_COUNT)
    if count == 1 or count % _TOKENLESS_AUDIO_LOG_EVERY == 0:
        logger.warning(
            'medical audio POST missing Authorization sid=%s tokenless_count=%s enforce=%s',
            str(sid or '')[:12],
            count,
            medical_transcribe_audio_require_auth(),
        )
    return count


def _request_bearer_present() -> bool:
    try:
        from siteapp import _supabase_bearer_token_from_request
        return bool(_supabase_bearer_token_from_request())
    except Exception:
        try:
            header = str(request.headers.get('Authorization') or '')
        except Exception:
            header = ''
        return header.startswith('Bearer ') and bool(header[7:].strip())


def _bind_live_session(sid: str, user_id: str) -> None:
    uid = str(user_id or '').strip()
    if sid and uid:
        _SOCKETIO_SESSION_OWNERS[sid] = uid


def _live_session_owner(sid: str) -> str:
    return str(_SOCKETIO_SESSION_OWNERS.get(sid) or '').strip()


def _live_session_bound_to_socket(sid: str) -> bool:
    return bool(sid) and sid in _SOCKETIO_BRIDGES and bool(_live_session_owner(sid))


def _live_session_http_caller_ok(sid: str):
    """HTTP audio POST must present the same doctor who started this sid.

    Old extension and helper builds may omit Authorization. Until
    MEDICAL_TRANSCRIBE_AUDIO_REQUIRE_AUTH is on, a bound sid with no Bearer
    token is accepted, logged, and counted. A present token is always checked.
    """
    owner = _live_session_owner(sid)
    if not owner or sid not in _SOCKETIO_BRIDGES:
        return False, (jsonify({'ok': False, 'error': 'Not found'}), 404)
    try:
        from siteapp import _supabase_user_id_from_request
        caller = _supabase_user_id_from_request()
    except Exception:
        caller = None
    if caller:
        if caller != owner:
            return False, (jsonify({'ok': False, 'error': 'Not found'}), 404)
        return True, None
    if not _request_bearer_present():
        _note_tokenless_audio_post(sid)
        if not medical_transcribe_audio_require_auth():
            return True, None
    return False, (jsonify({'ok': False, 'error': 'Authorization required'}), 401)


def cleanup_transcribe_socketio_bridge(sid: str) -> None:
    _SOCKETIO_SESSION_OWNERS.pop(sid, None)
    bridge = _SOCKETIO_BRIDGES.pop(sid, None)
    if not bridge:
        return
    bridge.close()
    logger.info('transcribe socketio cleanup sid=%s', sid)
    try:
        bridge.finish(stop_timeout_sec=5.0)
    except Exception:
        logger.debug('transcribe socketio cleanup finish failed', exc_info=True)


_LIVE_START_LOCK = threading.Lock()
_LIVE_START_HITS = {}


def _live_transcribe_start_allowed() -> bool:
    """Cap new live sessions per IP. Guest try-only streams have no account to bill."""
    forwarded = str(request.headers.get('X-Forwarded-For') or '').split(',')[0].strip()
    ip = forwarded or str(request.remote_addr or '').strip() or 'unknown'
    now = time.time()
    window = 10 * 60
    limit = 8
    with _LIVE_START_LOCK:
        hits = [stamp for stamp in _LIVE_START_HITS.get(ip, []) if now - stamp < window]
        if len(hits) >= limit:
            _LIVE_START_HITS[ip] = hits
            return False
        hits.append(now)
        _LIVE_START_HITS[ip] = hits
    return True


def medical_extension_socket_origin_allowed(config, origin) -> bool:
    """Apply the extension allowlist only to clients declaring extension mode.

    Chrome extension Socket.IO often omits Origin on WebSocket; accept an explicit
    extension_id in the start payload as a fallback, still gated by allowlist /
    SIMULATION_MODE.
    """
    cfg = config if isinstance(config, dict) else {}
    client = str(cfg.get("client") or cfg.get("client_type") or "").strip().lower()
    if client != "extension":
        return True

    configured = {
        item.strip()
        for item in str(os.environ.get("MEDICAL_EXTENSION_IDS") or "").split(",")
        if item.strip()
    }
    try:
        from flask import current_app
        simulation = bool(current_app.config.get("SIMULATION_MODE"))
    except Exception:
        simulation = str(os.environ.get("SIMULATION_MODE", "true")).lower() in ("1", "true", "yes")

    raw_origin = str(origin or "").strip()
    extension_id = ""
    if raw_origin.startswith("chrome-extension://"):
        extension_id = raw_origin[len("chrome-extension://"):].strip().strip("/")
    if not extension_id:
        extension_id = str(
            cfg.get("extension_id") or cfg.get("extensionId") or cfg.get("client_id") or ""
        ).strip()

    if extension_id and extension_id in configured:
        return True

    # Local simulation: allow unpacked extensions when allowlist is unset.
    # Also allow missing Origin (common for extension WebSocket) in simulation.
    if simulation and not configured:
        logger.warning(
            "transcribe socketio allowing extension in SIMULATION_MODE "
            "id=%s origin=%s",
            (extension_id or "-")[:32],
            (raw_origin or "-")[:64],
        )
        return True

    if not raw_origin and not extension_id:
        logger.warning("transcribe socketio extension rejected: missing origin and extension_id")
        return False
    if raw_origin and not raw_origin.startswith("chrome-extension://"):
        return False
    return False


def register_transcribe_socketio_handlers(socketio) -> None:
    """Medical live transcribe via Socket.IO (works behind CDN/proxy; raw /ws/transcribe may not)."""
    from flask import request

    def _emit_to_sid(sid: str, payload: dict, *, from_hub: bool = False) -> None:
        payload = _medical_live_glossary_payload(payload)

        def _do() -> None:
            try:
                socketio.emit('medical_transcribe_event', payload, room=sid)
            except Exception as e:
                logger.warning('transcribe socketio emit failed sid=%s: %s', sid, e)

        # AWS thread must hop to the gevent hub. The audio POST handler is
        # already on the hub — emit here so the waiting GET is woken now.
        if from_hub:
            _do()
            return
        _run_on_hub(_do)

    @socketio.on('medical_transcribe_start')
    def on_medical_transcribe_start(data):
        sid = request.sid
        cfg = data if isinstance(data, dict) else {}
        if not medical_extension_socket_origin_allowed(cfg, request.headers.get('Origin')):
            logger.warning('transcribe socketio rejected sid=%s reason=extension_origin_not_allowed', sid)
            _emit_to_sid(sid, {'type': 'error', 'error': 'extension_origin_not_allowed'})
            cleanup_transcribe_socketio_bridge(sid)
            return
        token = str(cfg.get('access_token') or cfg.get('accessToken') or '').strip()
        _user_id = None
        try:
            from medical_saas import medical_entitlement_for_access_token
            allowed, _user_id, reason = medical_entitlement_for_access_token(token)
        except Exception:
            logger.exception('transcribe socketio entitlement check failed sid=%s', sid)
            allowed, reason = False, 'medical_entitlement_unavailable'
        if not allowed or not _user_id:
            logger.warning('transcribe socketio rejected sid=%s reason=%s', sid, reason or 'medical_auth_required')
            _emit_to_sid(sid, {'type': 'error', 'error': reason or 'medical_auth_required'})
            cleanup_transcribe_socketio_bridge(sid)
            return
        # Dictate only: live ASR only from the Windows helper (not web/extension).
        if _user_id:
            try:
                from medical_saas import (
                    _medical_account_get,
                    medical_is_windows_helper_request,
                    medical_plan_capabilities,
                )
                plan = str(
                    (_medical_account_get(_user_id) or {}).get('subscription_plan') or ''
                ).strip().lower()
                caps = medical_plan_capabilities(plan)
                # Pilot, Professional, and Clinic keep live ASR on the website.
                if plan == 'starter' and caps.get('dictateOnly') and not medical_is_windows_helper_request(cfg):
                    logger.warning(
                        'transcribe socketio rejected sid=%s reason=dictate_only_helper_required',
                        sid,
                    )
                    _emit_to_sid(sid, {'type': 'error', 'error': 'dictate_only_helper_required'})
                    cleanup_transcribe_socketio_bridge(sid)
                    return
            except Exception:
                logger.exception('transcribe socketio dictate-only check failed sid=%s', sid)
        engine = str(cfg.get('engine') or '').strip().lower()
        logger.info('transcribe socketio start sid=%s engine=%s', sid, engine or 'aws')
        cleanup_transcribe_socketio_bridge(sid)
        user_room = f'qs_medical_live:{_user_id}' if _user_id else ''

        def _emit_watch(payload: dict) -> None:
            if not user_room:
                return
            _emit_to_sid(user_room, payload)

        if engine == 'soniox':
            # This helper asked for Soniox. Do not open Amazon if that fails.
            from soniox_stream import SonioxStreamBridge
            bridge = SonioxStreamBridge(
                send=lambda payload: _emit_to_sid(sid, payload),
                log_label=sid[:8],
            )
        else:
            bridge = TranscribeStreamBridge(
                lambda payload: _emit_to_sid(sid, payload),
                on_fatal=lambda: _SOCKETIO_BRIDGES.pop(sid, None),
                send_watch=_emit_watch if user_room else None,
            )
        _SOCKETIO_BRIDGES[sid] = bridge
        _bind_live_session(sid, _user_id)
        bridge.send_connected()
        bridge.handle_start_config({**cfg, 'action': 'start'})

    @socketio.on('medical_transcribe_watch')
    def on_medical_transcribe_watch(data):
        """Second client (Citrix typer) joins the doctor's finalized-text room."""
        from flask_socketio import join_room
        sid = request.sid
        cfg = data if isinstance(data, dict) else {}
        if not medical_extension_socket_origin_allowed(cfg, request.headers.get('Origin')):
            logger.warning('transcribe watch rejected sid=%s reason=extension_origin_not_allowed', sid)
            _emit_to_sid(sid, {'type': 'error', 'error': 'extension_origin_not_allowed'})
            return
        token = str(cfg.get('access_token') or cfg.get('accessToken') or '').strip()
        try:
            from medical_saas import medical_entitlement_for_access_token
            allowed, user_id, reason = medical_entitlement_for_access_token(token)
        except Exception:
            logger.exception('transcribe watch entitlement check failed sid=%s', sid)
            allowed, user_id, reason = False, None, 'medical_entitlement_unavailable'
        if not allowed or not user_id:
            logger.warning('transcribe watch rejected sid=%s reason=%s', sid, reason)
            _emit_to_sid(sid, {'type': 'error', 'error': reason or 'medical_auth_required'})
            return
        room = f'qs_medical_live:{user_id}'
        join_room(room)
        logger.info('transcribe watch joined sid=%s room=%s', sid, room)
        _emit_to_sid(sid, {'type': 'watching'})

    @socketio.on('medical_transcribe_audio')
    def on_medical_transcribe_audio(data):
        sid = request.sid
        if not _live_session_bound_to_socket(sid):
            return
        bridge = _SOCKETIO_BRIDGES.get(sid)
        if not bridge:
            return
        chunk = _coerce_audio_chunk(data)
        if not chunk:
            if data is not None:
                logger.warning(
                    'transcribe socketio audio ignored sid=%s type=%s',
                    sid,
                    type(data).__name__,
                )
            return
        bridge.handle_audio(chunk)
        if _live_low_volume_should_stop(bridge, chunk):
            return _stop_live_stream_for_low_volume(sid, bridge)
        # Let the waiting GET send its ping. Skipping this lets audio POSTs
        # starve the poll until Engine.IO expires the sid (~60s → Invalid session).
        _yield_hub()
        # Polling POST ack carries the latest transcript on the same HTTP
        # response. Do not emit() here — that wakes the GET and drops the sid.
        return _medical_live_glossary_payload(bridge.latest_audio_ack())

    @socketio.on('medical_transcribe_pause')
    def on_medical_transcribe_pause():
        """Client paused the mic. Park AWS and flush the long-poll GET from this hub."""
        sid = request.sid
        if not _live_session_bound_to_socket(sid):
            return {'ok': False, 'error': 'Not found'}
        bridge = _SOCKETIO_BRIDGES.get(sid)
        if not bridge:
            return {'ok': True}
        logger.info('transcribe socketio pause sid=%s', sid)
        try:
            bridge.handle_client_pause()
        except Exception:
            logger.debug('transcribe pause park failed', exc_info=True)
        return {'ok': True, 'type': 'paused'}

    @socketio.on('medical_transcribe_stop')
    def on_medical_transcribe_stop():
        sid = request.sid
        if not _live_session_bound_to_socket(sid):
            return
        _SOCKETIO_SESSION_OWNERS.pop(sid, None)
        bridge = _SOCKETIO_BRIDGES.pop(sid, None)
        if not bridge:
            return
        logger.info('transcribe socketio stop sid=%s', sid)
        bridge.close()
        result = bridge.finish(stop_timeout_sec=8.0)
        logger.info(
            'transcribe socketio done sid=%s chunks=%d last_rms=%d last_peak=%d transcript_len=%d partials=%d error=%s',
            sid,
            bridge._audio_chunks_received,
            bridge._last_audio_rms,
            bridge._last_audio_peak,
            len(str(result.get('transcript') or '')),
            len(result.get('partials') or []),
            result.get('error'),
        )
        _emit_to_sid(sid, result)


def run_transcribe_websocket_session(ws) -> dict:
    """Handle one browser/client WebSocket: PCM in → AWS Transcribe → transcript out."""
    logger.info('transcribe ws session opened')
    bridge = TranscribeStreamBridge(lambda payload: _ws_send_json_from_hub(ws, payload))
    authorized = False
    stopped_for_low_volume = False

    try:
        bridge.send_connected()
    except Exception as e:
        logger.warning('transcribe ws connected frame failed: %s', e)

    try:
        while not getattr(ws, 'closed', False):
            message = ws.receive()
            if message is None:
                logger.info('transcribe ws receive None (peer closed)')
                break

            if isinstance(message, str):
                cfg = _parse_start_config(message)
                action = str(cfg.get('action') or '').strip().lower()
                if action in ('start', 'config'):
                    if not authorized:
                        token = str(cfg.get('access_token') or cfg.get('accessToken') or '').strip()
                        try:
                            from medical_saas import medical_entitlement_for_access_token
                            allowed, _user_id, reason = medical_entitlement_for_access_token(token)
                        except Exception:
                            logger.exception('transcribe websocket entitlement check failed')
                            allowed, reason = False, 'medical_entitlement_unavailable'
                        if not allowed or not _user_id:
                            _ws_send_json(ws, {'type': 'error', 'error': reason or 'medical_auth_required'})
                            break
                        authorized = True
                    bridge.handle_start_config(cfg)
                    continue
                if action == 'stop':
                    break
                continue

            if isinstance(message, (bytes, bytearray)):
                if not authorized:
                    _ws_send_json(ws, {'type': 'error', 'error': 'medical_auth_required'})
                    break
                bridge.handle_audio(bytes(message))
                if _live_low_volume_should_stop(bridge, bytes(message)):
                    _stop_live_stream_for_low_volume('', bridge)
                    stopped_for_low_volume = True
                    break

        if stopped_for_low_volume:
            return {
                'type': 'error',
                'error': 'low_volume_timeout',
                'ok': False,
            }
        result_payload = bridge.finish()
        _ws_send_json(ws, result_payload)
        return result_payload

    except WebSocketError as e:
        logger.info('Transcribe WebSocket closed: %s', e)
        result_payload = bridge.finish()
        try:
            _ws_send_json(ws, result_payload)
        except Exception:
            pass
        return result_payload
    except BaseException as e:
        logger.exception('Transcribe WebSocket session error')
        result_payload = bridge.finish()
        result_payload['error'] = str(e)[:500]
        try:
            _ws_send_json(ws, result_payload)
        except Exception:
            pass
        return result_payload


def register_transcribe_websocket_routes(app: Flask) -> None:
    """Register /ws/transcribe (requires GeventWebSocketWorker — see Procfile)."""

    @app.route('/api/transcribe_stream_health', methods=['GET'])
    def api_transcribe_stream_health():
        """Probe AWS Transcribe Streaming from the running server (gunicorn + gevent)."""
        region = transcribe_stream_region()
        language = DEFAULT_LANGUAGE
        try:
            from gevent import monkey as _gevent_monkey
            gevent_patched = bool(_gevent_monkey.is_module_patched('threading'))
        except Exception:
            gevent_patched = 'gevent' in sys.modules
        t0 = time.time()
        session = AwsTranscribeStreamSession(region=region, language_code=language)
        try:
            session.start(timeout_sec=25)
            start_sec = round(time.time() - t0, 3)
            # Brief silence so AWS does not 15s-timeout before we stop.
            session.feed_audio(b'\x00\x00' * (DEFAULT_SAMPLE_RATE * 2 // 5))
            session.stop(timeout_sec=30)
            return jsonify({
                'ok': True,
                'region': region,
                'language_code': language,
                'start_sec': start_sec,
                'gevent_threading_patched': gevent_patched,
                'aws_region_env': (os.environ.get('AWS_REGION') or '').strip() or None,
                'medical_transcribe_stream_region_env': (
                    os.environ.get('MEDICAL_TRANSCRIBE_STREAM_REGION') or ''
                ).strip() or None,
            }), 200
        except BaseException as e:
            logger.exception('transcribe_stream_health failed')
            return jsonify({
                'ok': False,
                'region': region,
                'language_code': language,
                'error': str(e)[:500],
                'start_sec': round(time.time() - t0, 3),
                'gevent_threading_patched': gevent_patched,
                'aws_region_env': (os.environ.get('AWS_REGION') or '').strip() or None,
                'medical_transcribe_stream_region_env': (
                    os.environ.get('MEDICAL_TRANSCRIBE_STREAM_REGION') or ''
                ).strip() or None,
            }), 500

    @app.route('/api/transcribe_stream_active', methods=['GET'])
    def api_transcribe_stream_active():
        """Non-PHI debug view of currently accepted AWS Transcribe Streaming sessions."""
        expected = (os.environ.get('MEDICAL_MFA_ADMIN_SECRET') or '').strip()
        supplied = (
            request.headers.get('X-QS-MFA-Admin-Secret')
            or request.args.get('admin_secret')
            or ''
        )
        if (
            not expected
            or len(str(supplied)) != len(expected)
            or not __import__('secrets').compare_digest(str(supplied), expected)
        ):
            return jsonify({'error': 'Not found'}), 404
        return jsonify(active_transcribe_sessions_snapshot()), 200

    @app.route('/api/medical_transcribe_audio', methods=['POST'])
    def api_medical_transcribe_audio():
        """PCM in, latest transcript out on the same HTTP response.

        Socket.IO polling delivers acks on the long-poll GET. When that GET
        stalls, the UI freezes even though audio POSTs succeed. This path
        bypasses Engine.IO for the hot audio/transcript loop.
        """
        sid = str(request.args.get('sid') or request.headers.get('X-Socket-Id') or '').strip()
        if not sid:
            return jsonify({'ok': False, 'error': 'sid_required'}), 400
        allowed, denied = _live_session_http_caller_ok(sid)
        if not allowed:
            return denied
        bridge = _SOCKETIO_BRIDGES.get(sid)
        if not bridge:
            return jsonify({'ok': False, 'error': 'no_bridge'}), 409
        chunk = _coerce_audio_chunk(request.get_data(cache=False))
        if not chunk:
            return jsonify({'ok': False, 'error': 'empty_audio'}), 400
        bridge.handle_audio(chunk)
        if _live_low_volume_should_stop(bridge, chunk):
            # 200 keeps the helper from treating this like a missing bridge and
            # continuing on the socket.
            return jsonify(_stop_live_stream_for_low_volume(sid, bridge)), 200
        _yield_hub()
        payload = _medical_live_glossary_payload(bridge.latest_audio_ack())
        if not payload:
            return jsonify({'ok': True}), 200
        return jsonify(payload), 200

    @app.route('/ws/transcribe')
    def ws_transcribe_route():
        ws = request.environ.get('wsgi.websocket')
        if ws is None:
            logger.warning('transcribe ws upgrade missing (not GeventWebSocketWorker?)')
            return (
                'WebSocket upgrade required. '
                'Send PCM int16 mono audio; JSON {"action":"stop"} to finish.',
                400,
                {'Content-Type': 'text/plain; charset=utf-8'},
            )
        logger.info('transcribe ws upgrade ok')
        run_transcribe_websocket_session(ws)
        logger.info('transcribe ws session closed')
        return ''
