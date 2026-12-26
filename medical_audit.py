"""Append-only server writer for the medical patient-data diary."""

from __future__ import annotations

import logging
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

ACTIONS = ("open", "create", "upload", "export", "delete")
RESULTS = ("approved", "denied")

_LOCK = threading.Lock()
_MEMORY: List[Dict[str, Any]] = []
_MEMORY_ONLY = False


def reset_audit_for_tests():
    global _MEMORY_ONLY
    with _LOCK:
        _MEMORY.clear()
        _MEMORY_ONLY = True


def memory_rows() -> List[Dict[str, Any]]:
    with _LOCK:
        return [dict(row) for row in _MEMORY]


def normalize_patient_id(raw) -> str:
    return re.sub(r"\D+", "", str(raw or ""))[:20]


def patient_id_from_metadata(metadata) -> str:
    md = metadata if isinstance(metadata, dict) else {}
    try:
        from medical_phi import open_patient_fields
        opened = open_patient_fields(md)
    except Exception:
        opened = md
    return normalize_patient_id((opened or {}).get("patient_id_number"))


def _row(doctor_id, patient_id, job_id, action, result, ip) -> Dict[str, Any]:
    return {
        "doctor_id": str(doctor_id or "").strip(),
        "patient_id": normalize_patient_id(patient_id),
        "job_id": str(job_id or "").strip()[:80],
        "action": action,
        "result": result,
        "ip": str(ip or "").strip()[:80],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def write_event(
    *,
    doctor_id,
    action,
    result,
    ip,
    patient_id="",
    job_id="",
    http_request: Optional[Callable] = None,
) -> bool:
    """Insert one diary row. Never updates or deletes. Failures are logged and do not raise."""
    doctor = str(doctor_id or "").strip()
    action_name = str(action or "").strip()
    result_name = str(result or "").strip()
    if not doctor or action_name not in ACTIONS or result_name not in RESULTS:
        logging.warning("audit_log skipped invalid event action=%s result=%s", action_name, result_name)
        return False
    row = _row(doctor, patient_id, job_id, action_name, result_name, ip)
    with _LOCK:
        memory_only = _MEMORY_ONLY
        if memory_only:
            _MEMORY.append(dict(row))
            return True
    url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    if not url or not key or http_request is None:
        logging.warning("audit_log write skipped: Supabase is not configured")
        return False
    try:
        response = http_request(
            "POST",
            f"{url}/rest/v1/audit_log",
            headers={
                "Authorization": f"Bearer {key}",
                "apikey": key,
                "Content-Type": "application/json",
                "Prefer": "return=minimal",
            },
            json={
                "doctor_id": row["doctor_id"],
                "patient_id": row["patient_id"],
                "job_id": row["job_id"],
                "action": row["action"],
                "result": row["result"],
                "ip": row["ip"],
            },
            timeout=8,
        )
        if getattr(response, "status_code", 500) >= 300:
            logging.warning("audit_log insert HTTP %s", getattr(response, "status_code", "?"))
            return False
        return True
    except Exception:
        logging.exception("audit_log insert failed")
        return False
