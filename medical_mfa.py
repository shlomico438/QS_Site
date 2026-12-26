"""Server-side TOTP / AAL2 gate for stored medical patient data."""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import quote

MFA_UNLOCK_HOURS = 12
MFA_MAX_FAILURES = 10
MFA_LOCK_MINUTES = 15
MFA_CODE_DIGITS = 6

_STORE_LOCK = threading.Lock()
_MEMORY_STATE: Dict[str, Dict[str, Any]] = {}
_TABLE_OK: Optional[bool] = None


def reset_mfa_state_for_tests():
    global _TABLE_OK
    with _STORE_LOCK:
        _MEMORY_STATE.clear()
        _TABLE_OK = False


def jwt_payload(token: str) -> Dict[str, Any]:
    raw = str(token or "").strip()
    parts = raw.split(".")
    if len(parts) < 2:
        return {}
    padded = parts[1] + ("=" * (-len(parts[1]) % 4))
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def jwt_aal(token: str) -> str:
    payload = jwt_payload(token)
    aal = str(payload.get("aal") or "").strip().lower()
    return aal or "aal1"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if not dt:
        return None
    return dt.astimezone(timezone.utc).isoformat()


def _empty_state(user_id: str) -> Dict[str, Any]:
    return {
        "user_id": user_id,
        "mfa_verified_at": None,
        "fail_count": 0,
        "locked_until": None,
    }


def _supabase_rest() -> Tuple[str, Dict[str, str]]:
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    headers = {
        "Authorization": f"Bearer {key}",
        "apikey": key,
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    return url, headers


def _table_available(http_request: Callable) -> bool:
    global _TABLE_OK
    if _TABLE_OK is not None:
        return _TABLE_OK
    url, headers = _supabase_rest()
    if not url or "Authorization" not in headers or headers["Authorization"] == "Bearer ":
        _TABLE_OK = False
        return False
    try:
        r = http_request(
            "GET",
            f"{url}/rest/v1/medical_mfa_state?select=user_id&limit=1",
            headers=headers,
            timeout=8,
        )
        _TABLE_OK = r.status_code == 200
    except Exception:
        _TABLE_OK = False
    if not _TABLE_OK:
        logging.warning("medical_mfa_state table unavailable; using in-memory MFA state")
    return bool(_TABLE_OK)


def load_state(user_id: str, http_request: Optional[Callable] = None) -> Dict[str, Any]:
    uid = str(user_id or "").strip()
    if not uid:
        return _empty_state("")
    if http_request and _table_available(http_request):
        url, headers = _supabase_rest()
        try:
            r = http_request(
                "GET",
                f"{url}/rest/v1/medical_mfa_state?user_id=eq.{quote(uid, safe='')}&select=*&limit=1",
                headers=headers,
                timeout=8,
            )
            rows = r.json() if r.status_code == 200 and r.content else []
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                row = rows[0]
                return {
                    "user_id": uid,
                    "mfa_verified_at": row.get("mfa_verified_at"),
                    "fail_count": int(row.get("fail_count") or 0),
                    "locked_until": row.get("locked_until"),
                }
        except Exception:
            logging.exception("medical MFA state load failed user=%s", uid[:8])
    with _STORE_LOCK:
        stored = dict(_MEMORY_STATE.get(uid) or _empty_state(uid))
    return stored


def save_state(user_id: str, state: Dict[str, Any], http_request: Optional[Callable] = None) -> Dict[str, Any]:
    uid = str(user_id or "").strip()
    row = {
        "user_id": uid,
        "mfa_verified_at": state.get("mfa_verified_at"),
        "fail_count": int(state.get("fail_count") or 0),
        "locked_until": state.get("locked_until"),
        "updated_at": _iso(_now()),
    }
    with _STORE_LOCK:
        _MEMORY_STATE[uid] = {
            "user_id": uid,
            "mfa_verified_at": row["mfa_verified_at"],
            "fail_count": row["fail_count"],
            "locked_until": row["locked_until"],
        }
    if http_request and _table_available(http_request):
        url, headers = _supabase_rest()
        try:
            http_request(
                "POST",
                f"{url}/rest/v1/medical_mfa_state",
                headers={**headers, "Prefer": "resolution=merge-duplicates,return=representation"},
                json=row,
                timeout=8,
            )
        except Exception:
            logging.exception("medical MFA state save failed user=%s", uid[:8])
    return load_state(uid, http_request=None)


def clear_state(user_id: str, http_request: Optional[Callable] = None) -> None:
    save_state(
        user_id,
        {"mfa_verified_at": None, "fail_count": 0, "locked_until": None},
        http_request=http_request,
    )


def lock_remaining_seconds(state: Dict[str, Any], now: Optional[datetime] = None) -> int:
    until = _parse_dt(state.get("locked_until"))
    if not until:
        return 0
    current = now or _now()
    remain = int((until - current).total_seconds())
    return remain if remain > 0 else 0


def unlock_is_fresh(state: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    verified = _parse_dt(state.get("mfa_verified_at"))
    if not verified:
        return False
    current = now or _now()
    return (current - verified) <= timedelta(hours=MFA_UNLOCK_HOURS)


def stored_access_allowed(user_id: str, token: str, http_request: Optional[Callable] = None) -> Tuple[bool, str]:
    if jwt_aal(token) != "aal2":
        return False, "aal2_required"
    state = load_state(user_id, http_request=http_request)
    if not unlock_is_fresh(state):
        return False, "aal2_required"
    return True, ""


def record_failure(user_id: str, http_request: Optional[Callable] = None) -> Dict[str, Any]:
    state = load_state(user_id, http_request=http_request)
    if lock_remaining_seconds(state) > 0:
        return state
    fails = int(state.get("fail_count") or 0) + 1
    locked_until = state.get("locked_until")
    if fails >= MFA_MAX_FAILURES:
        locked_until = _iso(_now() + timedelta(minutes=MFA_LOCK_MINUTES))
        fails = MFA_MAX_FAILURES
    return save_state(
        user_id,
        {
            "mfa_verified_at": state.get("mfa_verified_at"),
            "fail_count": fails,
            "locked_until": locked_until,
        },
        http_request=http_request,
    )


def record_success(user_id: str, http_request: Optional[Callable] = None) -> Dict[str, Any]:
    return save_state(
        user_id,
        {
            "mfa_verified_at": _iso(_now()),
            "fail_count": 0,
            "locked_until": None,
        },
        http_request=http_request,
    )


def normalize_totp_code(raw) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return digits[:MFA_CODE_DIGITS]


def qr_code_data_url(qr_code: str) -> str:
    """Turn a Supabase TOTP QR payload into an img-safe data URL."""
    raw = str(qr_code or "").strip()
    if not raw:
        return ""
    if raw.startswith("data:image"):
        return raw
    return "data:image/svg+xml;charset=utf-8," + quote(raw, safe="")


def verified_totp_factor(user_data: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    factors = []
    if isinstance(user_data, dict):
        factors = user_data.get("factors") or (user_data.get("user") or {}).get("factors") or []
    if not isinstance(factors, list):
        return None
    for factor in factors:
        if not isinstance(factor, dict):
            continue
        if str(factor.get("factor_type") or factor.get("type") or "").lower() != "totp":
            continue
        if str(factor.get("status") or "").lower() == "verified":
            return factor
    return None


def unverified_totp_factor(user_data: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    factors = []
    if isinstance(user_data, dict):
        factors = user_data.get("factors") or (user_data.get("user") or {}).get("factors") or []
    if not isinstance(factors, list):
        return None
    for factor in factors:
        if not isinstance(factor, dict):
            continue
        if str(factor.get("factor_type") or factor.get("type") or "").lower() != "totp":
            continue
        if str(factor.get("status") or "").lower() != "verified":
            return factor
    return None


def totp_factors(user_data: Optional[Dict[str, Any]]) -> list:
    factors = []
    if isinstance(user_data, dict):
        factors = user_data.get("factors") or (user_data.get("user") or {}).get("factors") or []
    if not isinstance(factors, list):
        return []
    out = []
    for factor in factors:
        if not isinstance(factor, dict):
            continue
        if str(factor.get("factor_type") or factor.get("type") or "").lower() == "totp":
            out.append(factor)
    return out


CURRENT_VISIT_GRACE_HOURS = 2
_READY_STATUSES = ("processed", "completed", "exported")


def medical_job_needs_stored_aal2(row: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> bool:
    """True when a completed medical visit is old enough to count as stored chart data."""
    if not isinstance(row, dict):
        return False
    status = str(row.get("status") or "").strip().lower()
    result_key = str(row.get("result_s3_key") or "").strip()
    if status not in _READY_STATUSES and not result_key:
        return False
    created = _parse_dt(row.get("created_at"))
    if created and ((now or _now()) - created) <= timedelta(hours=CURRENT_VISIT_GRACE_HOURS):
        return False
    return True


def _auth_base() -> Tuple[str, str]:
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    key = (
        (os.environ.get("SUPABASE_ANON_KEY") or "").strip()
        or (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    )
    return url, key


def _user_headers(token: str) -> Dict[str, str]:
    _url, key = _auth_base()
    return {
        "Authorization": f"Bearer {str(token or '').strip()}",
        "apikey": key,
        "Content-Type": "application/json",
    }


def _admin_headers() -> Dict[str, str]:
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    return {
        "Authorization": f"Bearer {key}",
        "apikey": key,
        "Content-Type": "application/json",
    }


def _json_body(response) -> Dict[str, Any]:
    try:
        data = response.json() if response is not None and response.content else {}
    except Exception:
        data = {}
    return data if isinstance(data, dict) else {}


def enroll_totp(token: str, http_request: Callable) -> Tuple[Optional[Dict[str, Any]], str]:
    url, key = _auth_base()
    if not url or not key or not token:
        return None, "mfa_unavailable"
    try:
        r = http_request(
            "POST",
            f"{url}/auth/v1/factors",
            headers=_user_headers(token),
            json={"factor_type": "totp", "friendly_name": "QuickScribe"},
            timeout=12,
        )
    except Exception:
        logging.exception("medical MFA enroll failed")
        return None, "mfa_unavailable"
    body = _json_body(r)
    if r.status_code >= 400:
        logging.warning("medical MFA enroll HTTP %s", r.status_code)
        return None, str(body.get("msg") or body.get("error") or "mfa_enroll_failed")
    totp = body.get("totp") if isinstance(body.get("totp"), dict) else {}
    factor_id = str(body.get("id") or "").strip()
    if not factor_id:
        return None, "mfa_enroll_failed"
    return {
        "factor_id": factor_id,
        "qr_code": qr_code_data_url(totp.get("qr_code") or ""),
        "secret": totp.get("secret") or "",
        "uri": totp.get("uri") or "",
    }, ""


def unenroll_factor(token: str, factor_id: str, http_request: Callable) -> bool:
    url, key = _auth_base()
    fid = str(factor_id or "").strip()
    if not url or not key or not token or not fid:
        return False
    try:
        r = http_request(
            "DELETE",
            f"{url}/auth/v1/factors/{quote(fid, safe='')}",
            headers=_user_headers(token),
            timeout=12,
        )
        return r.status_code < 400
    except Exception:
        logging.exception("medical MFA unenroll failed")
        return False


def admin_delete_factor(user_id: str, factor_id: str, http_request: Callable) -> bool:
    url, _key = _auth_base()
    uid = str(user_id or "").strip()
    fid = str(factor_id or "").strip()
    service = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    if not url or not service or not uid or not fid:
        return False
    try:
        r = http_request(
            "DELETE",
            f"{url}/auth/v1/admin/users/{quote(uid, safe='')}/factors/{quote(fid, safe='')}",
            headers=_admin_headers(),
            timeout=12,
        )
        return r.status_code < 400
    except Exception:
        logging.exception("medical MFA admin delete failed")
        return False


def challenge_and_verify(token: str, factor_id: str, code: str, http_request: Callable) -> Tuple[Optional[Dict[str, Any]], str]:
    url, key = _auth_base()
    fid = str(factor_id or "").strip()
    digits = normalize_totp_code(code)
    if not url or not key or not token or not fid:
        return None, "mfa_unavailable"
    if len(digits) != MFA_CODE_DIGITS:
        return None, "invalid_code"
    request_kw = {"timeout": 12, "retries": 3, "acquire_timeout_sec": 2.5}
    try:
        challenge = http_request(
            "POST",
            f"{url}/auth/v1/factors/{quote(fid, safe='')}/challenge",
            headers=_user_headers(token),
            json={},
            **request_kw,
        )
    except Exception:
        logging.exception("medical MFA challenge failed")
        return None, "mfa_unavailable"
    challenge_body = _json_body(challenge)
    challenge_id = str(challenge_body.get("id") or "").strip()
    if challenge.status_code >= 400 or not challenge_id:
        logging.warning(
            "medical MFA challenge HTTP %s error=%s",
            challenge.status_code,
            challenge_body.get("error_code") or challenge_body.get("msg") or challenge_body.get("error") or "",
        )
        return None, "mfa_challenge_failed"
    try:
        verified = http_request(
            "POST",
            f"{url}/auth/v1/factors/{quote(fid, safe='')}/verify",
            headers=_user_headers(token),
            json={"challenge_id": challenge_id, "code": digits},
            **request_kw,
        )
    except Exception:
        logging.exception("medical MFA verify failed")
        return None, "mfa_unavailable"
    body = _json_body(verified)
    if verified.status_code >= 400:
        logging.warning(
            "medical MFA verify HTTP %s error=%s",
            verified.status_code,
            body.get("error_code") or body.get("msg") or body.get("error") or "",
        )
        if verified.status_code >= 500:
            return None, "mfa_unavailable"
        return None, "invalid_code"
    access = str(body.get("access_token") or "").strip()
    refresh = str(body.get("refresh_token") or "").strip()
    if not access:
        return None, "mfa_verify_failed"
    return {
        "access_token": access,
        "refresh_token": refresh,
        "expires_in": body.get("expires_in"),
        "token_type": body.get("token_type") or "bearer",
    }, ""
