# -*- coding: utf-8 -*-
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

req = urllib.request.Request(
    f"{base}/rest/v1/doctor_prompt_profiles?user_id=eq.{uid}&select=active_prompt,version",
    headers={k: v for k, v in headers.items() if k != "Prefer"},
)
with urllib.request.urlopen(req, timeout=60) as resp:
    row = json.load(resp)[0]

old = row["active_prompt"]
old_block = (
    "- HARD REQUIREMENT for EMG/NCS: when the doctor dictates raw numbers (Right/Left Median/Ulnar "
    "Motor/Sensory latency, amplitude, conduction velocity, grades), copy EVERY number with side, nerve, "
    "and modality in uppercase English BEFORE any interpretation. NEVER keep only a summary such as "
    "\"CTS קשה מימין\" / \"severe CTS on the right\" if numbers were dictated. Keep numbers AND interpretation.\n"
    "- ASR often writes Median Motor as Milan Mutter / Mian Mutter and Median as Mian; restore Median Motor / "
    "Median when the EMG context is clear, and still keep the numbers that followed.\n"
    "- Prefer brevity elsewhere, but brevity must NEVER drop dictated EMG/NCS numeric values, units, or laterality.\n"
)
new_block = (
    "- HARD REQUIREMENT for numbers: keep EVERY dictated number wherever it appears—not only EMG. "
    "That includes doses, ages, durations, ROM/strength grades, vitals, lab values, imaging measurements, "
    "and EMG/NCS (Right/Left Median/Ulnar Motor/Sensory latency, amplitude, velocity, grades). "
    "Copy each number with its label/side/units. For EMG/NCS, put the raw values BEFORE any interpretation "
    "(פוענח). NEVER replace a dictated numeric list with only a conclusion such as "
    "\"CTS קשה מימין\" / \"severe CTS on the right\". Keep numbers AND interpretation when both were dictated.\n"
    "- ASR often writes Median Motor as Milan Mutter / Mian Mutter and Median as Mian; restore Median Motor / "
    "Median when the EMG context is clear, and still keep the numbers that followed.\n"
    "- Prefer brevity elsewhere, but brevity must NEVER drop dictated numbers, units, or laterality.\n"
)
if old_block not in old:
    raise SystemExit("expected HARD REQUIREMENT block not found")
new_prompt = old.replace(old_block, new_block)
vid = int(row.get("version") or 0) + 1
payload = {"active_prompt": new_prompt, "candidate_prompt": new_prompt, "version": vid}
body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
patch = urllib.request.Request(
    f"{base}/rest/v1/doctor_prompt_profiles?user_id=eq.{uid}",
    data=body,
    headers=headers,
    method="PATCH",
)
with urllib.request.urlopen(patch, timeout=60) as resp:
    updated = json.load(resp)
print("ok version", updated[0].get("version"), "chars", len(new_prompt))
