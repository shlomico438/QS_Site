# -*- coding: utf-8 -*-
"""Strengthen this doctor's Task2 prompt so EMG raw numbers are never dropped."""
import json
import os
import urllib.request
from pathlib import Path

for line in Path(".env").read_text(encoding="utf-8").splitlines():
    if not line.strip() or line.strip().startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    k = k.strip()
    v = v.strip().strip('"').strip("'")
    if k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"):
        os.environ[k] = v

uid = "27754f46-4c26-4861-8570-9f862983fc42"
base = os.environ["SUPABASE_URL"].rstrip("/")
key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
headers = {
    "apikey": key,
    "Authorization": f"Bearer {key}",
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": "QuickScribeSite/1.0",
    "Prefer": "return=representation",
}

old = Path("_tmp_doctor_job/active_prompt.txt").read_text(encoding="utf-8")
replacements = [
    (
        "[Optional ancillary-test block when a test is discussed, usually after exam findings and before DIAGNOSIS. Example structure only, do not invent values:]\n"
        "EMG\n"
        "מ-[date] –\n\n"
        "[test numeric/raw values in uppercase English when dictated, preserving laterality and units]\n\n"
        "[test interpretation paragraph beginning פוענח when supported]\n",
        "[Optional ancillary-test block when a test is discussed, usually after exam findings and before DIAGNOSIS. Example structure only, do not invent values:]\n"
        "EMG\n"
        "מ-[date] –\n\n"
        "[ALL dictated raw values in uppercase English, e.g. RIGHT MEDIAN MOTOR … ms / … mV / … m/s; LEFT MEDIAN MOTOR …; ULNAR … — never invent values]\n\n"
        "[test interpretation paragraph beginning פוענח when supported — only AFTER the raw values]\n",
    ),
    (
        "- If ancillary testing such as EMG is discussed, place it in chief_complaint after the exam findings "
        "and before DIAGNOSIS. Use a short label line such as EMG, then date line, raw dictated values in "
        "uppercase English when available, then interpretation beginning פוענח when supported.\n"
        "- Preserve raw test values, laterality, units, dates, and English abbreviations exactly when documented; "
        "do not normalize away clinically relevant raw values.\n",
        "- If ancillary testing such as EMG/NCS (בדיקת עזר) is discussed, place it in chief_complaint after the "
        "exam findings and before DIAGNOSIS. Use a short label line such as EMG, then date line, then the raw "
        "dictated values, then interpretation beginning פוענח when supported.\n"
        "- HARD REQUIREMENT for EMG/NCS: when the doctor dictates raw numbers (Right/Left Median/Ulnar "
        "Motor/Sensory latency, amplitude, conduction velocity, grades), copy EVERY number with side, nerve, "
        "and modality in uppercase English BEFORE any interpretation. NEVER keep only a summary such as "
        "\"CTS קשה מימין\" / \"severe CTS on the right\" if numbers were dictated. Keep numbers AND interpretation.\n"
        "- ASR often writes Median Motor as Milan Mutter / Mian Mutter and Median as Mian; restore Median Motor / "
        "Median when the EMG context is clear, and still keep the numbers that followed.\n"
        "- Prefer brevity elsewhere, but brevity must NEVER drop dictated EMG/NCS numeric values, units, or laterality.\n",
    ),
]
new_prompt = old
for a, b in replacements:
    if a not in new_prompt:
        raise SystemExit(f"expected block not found: {a[:80]!r}")
    new_prompt = new_prompt.replace(a, b)
if "HARD REQUIREMENT for EMG/NCS" not in new_prompt:
    raise SystemExit("patch failed")

# bump version
req = urllib.request.Request(
    f"{base}/rest/v1/doctor_prompt_profiles?user_id=eq.{uid}&select=id,version",
    headers={k: v for k, v in headers.items() if k != "Prefer"},
)
with urllib.request.urlopen(req, timeout=60) as resp:
    rows = json.load(resp)
row = rows[0]
vid = int(row.get("version") or 0) + 1
payload = {
    "active_prompt": new_prompt,
    "candidate_prompt": new_prompt,
    "version": vid,
}
body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
patch = urllib.request.Request(
    f"{base}/rest/v1/doctor_prompt_profiles?user_id=eq.{uid}",
    data=body,
    headers=headers,
    method="PATCH",
)
with urllib.request.urlopen(patch, timeout=60) as resp:
    updated = json.load(resp)
Path("_tmp_doctor_job/active_prompt_patched.txt").write_text(new_prompt, encoding="utf-8")
print("updated", updated[0]["id"] if updated else "?", "version", updated[0].get("version") if updated else vid)
print("chars", len(new_prompt))
