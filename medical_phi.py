"""Encrypt medical patient name and ID before they are stored in Supabase.

The Fernet key stays on the backend (MEDICAL_PHI_FERNET_KEY). Ciphertext may sit
in jobs.metadata; plaintext is restored only in memory for the signed-in owner.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re

from cryptography.fernet import Fernet, InvalidToken

_ENC_PREFIX = "qs1:"
_PLAIN_NAME_KEYS = ("patient_name", "patientName")
_PLAIN_ID_KEYS = ("patient_id_number", "patientIdNumber", "national_id")
_ENC_NAME = "patient_name_enc"
_ENC_ID = "patient_id_number_enc"
MEDICAL_PUBLIC_LIST_LABEL = "ביקור"

_PROCESS_FERNET = None
_WARNED_DERIVED_KEY = False


def _simulation_mode():
    return str(os.environ.get("SIMULATION_MODE", "true")).lower() in ("1", "true", "yes")


def _fernet_from_secret(secret: str) -> Fernet:
    digest = hashlib.sha256(b"quickscribe-medical-phi-v1|" + secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _normalize_fernet_key(raw) -> str:
    """Return a Fernet key, restoring Base64 padding dropped by some local launchers.

    Cursor/VS Code envFile can load MEDICAL_PHI_FERNET_KEY without the trailing
    '='. Production keeps the full 44-character key, so the same secret works
    there and fails in local simulation.
    """
    text = str(raw or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    if text and (len(text) % 4):
        text += "=" * ((-len(text)) % 4)
    return text


def _fernet():
    """Return the process Fernet instance, or None when production has no key."""
    global _PROCESS_FERNET, _WARNED_DERIVED_KEY
    if _PROCESS_FERNET is not None:
        return _PROCESS_FERNET
    raw = _normalize_fernet_key(os.environ.get("MEDICAL_PHI_FERNET_KEY"))
    if raw:
        try:
            _PROCESS_FERNET = Fernet(raw.encode("ascii"))
            return _PROCESS_FERNET
        except Exception:
            logging.error("MEDICAL_PHI_FERNET_KEY is set but is not a valid Fernet key")
            return None
    if _simulation_mode():
        seed = (os.environ.get("SECRET_KEY") or "qs-simulation-medical-phi").strip()
        _PROCESS_FERNET = _fernet_from_secret(seed)
        if not _WARNED_DERIVED_KEY:
            logging.warning(
                "MEDICAL_PHI_FERNET_KEY is missing; using a simulation-only derived key"
            )
            _WARNED_DERIVED_KEY = True
        return _PROCESS_FERNET
    logging.error("MEDICAL_PHI_FERNET_KEY is missing; refusing to store patient identifiers")
    return None


def phi_crypto_ready() -> bool:
    return _fernet() is not None


def explicit_phi_key_configured() -> bool:
    """True only when MEDICAL_PHI_FERNET_KEY is set to a valid Fernet key.

    Lazy backfill and the one-shot backfill script must not persist ciphertext
    produced from a simulation-derived key.
    """
    raw = _normalize_fernet_key(os.environ.get("MEDICAL_PHI_FERNET_KEY"))
    return bool(raw) and phi_crypto_ready()


def reset_phi_crypto_for_tests() -> None:
    global _PROCESS_FERNET, _WARNED_DERIVED_KEY
    _PROCESS_FERNET = None
    _WARNED_DERIVED_KEY = False


def encrypt_phi(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    fernet = _fernet()
    if fernet is None:
        raise RuntimeError("medical PHI encryption key is not configured")
    token = fernet.encrypt(text.encode("utf-8")).decode("ascii")
    return _ENC_PREFIX + token


def decrypt_phi(value) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if not raw.startswith(_ENC_PREFIX):
        return ""
    fernet = _fernet()
    if fernet is None:
        return ""
    try:
        return fernet.decrypt(raw[len(_ENC_PREFIX):].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        logging.warning("medical PHI decrypt failed")
        return ""


def _digits_id(value) -> str:
    return re.sub(r"\D+", "", str(value or ""))[:20]


def metadata_has_plaintext_phi(metadata) -> bool:
    md = metadata if isinstance(metadata, dict) else {}
    if any(str(md.get(key) or "").strip() for key in _PLAIN_NAME_KEYS + _PLAIN_ID_KEYS):
        return True
    name_enc = str(md.get(_ENC_NAME) or "").strip()
    display = str(md.get("display_name") or "").strip()
    original = str(md.get("original_filename") or "").strip()
    opened_name = decrypt_phi(name_enc) if name_enc else ""
    if opened_name and display and display == opened_name:
        return True
    if opened_name and original and original == opened_name:
        return True
    return False


def public_medical_display_name(visit_date=None) -> str:
    # The visit date stays in metadata.visit_date. The public list label is
    # "ביקור" whenever the doctor did not enter a patient name.
    return MEDICAL_PUBLIC_LIST_LABEL


def open_patient_fields(metadata) -> dict:
    """Return plaintext patient_name / patient_id_number for the owner UI.

    Prefers ciphertext. Falls back to leftover plaintext so the list still works
    until backfill finishes. Never returns ciphertext.
    """
    md = metadata if isinstance(metadata, dict) else {}
    name = decrypt_phi(md.get(_ENC_NAME))
    if not name:
        name = str(md.get("patient_name") or md.get("patientName") or "").strip()
    pid = decrypt_phi(md.get(_ENC_ID))
    if not pid:
        pid = _digits_id(
            md.get("patient_id_number") or md.get("patientIdNumber") or md.get("national_id") or ""
        )
    else:
        pid = _digits_id(pid)
    return {
        "patient_name": name[:120],
        "patient_id_number": pid,
        "visit_date": str(md.get("visit_date") or md.get("patient_visit_date") or "").strip(),
    }


def seal_medical_metadata(metadata, *, patient_name=None, patient_id_number=None, visit_date=None, clear_id=False):
    """Write ciphertext into metadata and strip plaintext identifiers.

    patient_name / patient_id_number None means keep the current value (opened
    from ciphertext or leftover plaintext). Empty string clears that field.
    """
    md = dict(metadata) if isinstance(metadata, dict) else {}
    opened = open_patient_fields(md)
    if patient_name is None:
        name = opened["patient_name"]
    else:
        name = str(patient_name or "").strip()[:120]
    if clear_id:
        pid = ""
    elif patient_id_number is None:
        pid = opened["patient_id_number"]
    else:
        pid = _digits_id(patient_id_number)

    if visit_date is not None:
        visit = str(visit_date or "").strip()
        if visit:
            md["visit_date"] = visit
        else:
            md.pop("visit_date", None)
            md.pop("patient_visit_date", None)
    visit = str(md.get("visit_date") or md.get("patient_visit_date") or "").strip()

    if name:
        md[_ENC_NAME] = encrypt_phi(name)
    else:
        md.pop(_ENC_NAME, None)
    if pid:
        md[_ENC_ID] = encrypt_phi(pid)
    else:
        md.pop(_ENC_ID, None)

    for key in _PLAIN_NAME_KEYS + _PLAIN_ID_KEYS:
        md.pop(key, None)

    label = public_medical_display_name(visit)
    md["display_name"] = label
    md["original_filename"] = label
    return md


def client_safe_metadata(metadata, *, medical=False):
    """Metadata for the signed-in browser: decrypted identifiers, no ciphertext."""
    md = dict(metadata) if isinstance(metadata, dict) else {}
    opened = open_patient_fields(md) if medical else {
        "patient_name": str(md.get("patient_name") or "").strip(),
        "patient_id_number": _digits_id(md.get("patient_id_number") or ""),
        "visit_date": str(md.get("visit_date") or "").strip(),
    }
    md.pop(_ENC_NAME, None)
    md.pop(_ENC_ID, None)
    for key in _PLAIN_NAME_KEYS + _PLAIN_ID_KEYS:
        md.pop(key, None)
    if medical:
        if opened["patient_name"]:
            md["patient_name"] = opened["patient_name"]
        if opened["patient_id_number"]:
            md["patient_id_number"] = opened["patient_id_number"]
        if opened["visit_date"]:
            md["visit_date"] = opened["visit_date"]
        md["display_name"] = opened["patient_name"] or public_medical_display_name(opened["visit_date"])
    return md
