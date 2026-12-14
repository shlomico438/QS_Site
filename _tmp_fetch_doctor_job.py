# -*- coding: utf-8 -*-
import json
import os
import re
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
url = (
    f"{base}/rest/v1/jobs?select=*&user_id=eq.{uid}"
    f"&order=created_at.desc&limit=2"
)
req = urllib.request.Request(
    url,
    headers={
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "User-Agent": "QuickScribeSite/1.0",
    },
)
with urllib.request.urlopen(req, timeout=60) as resp:
    data = json.load(resp)

print("n", len(data))
out_dir = Path("_tmp_doctor_job")
out_dir.mkdir(exist_ok=True)
for i, j in enumerate(data):
    print("====", j.get("id"), j.get("created_at"), j.get("status"))
    keys = sorted(j.keys())
    print("keys sample", [k for k in keys if "medical" in k or "transcript" in k or "exam" in k or "chief" in k])
    path = out_dir / f"job_{i}.json"
    path.write_text(json.dumps(j, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", path)

    exam = str(j.get("medical_examination_transcript") or j.get("examination_transcript") or "")
    chief = str(j.get("medical_chief_complaint") or "")
    tr = str(j.get("corrected_transcript") or j.get("clean_transcript") or j.get("transcript") or "")
    meta = j.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except Exception:
            meta = {}
    fmt = meta.get("format") or meta.get("summary") or {}
    print("exam_len", len(exam), "chief_len", len(chief), "tr_len", len(tr))
    for label, text in (("TRANSCRIPT", tr), ("EXAM", exam), ("CHIEF", chief)):
        hits = []
        for pat in (r"EMG", r"median", r"Milan", r"Mutter", r"מדיאן", r"מילן", r"\dms\b", r"m/s", r"μV", r"uV", r"latency"):
            if re.search(pat, text, re.I):
                hits.append(pat)
        print(label, "hits", hits)
        if hits:
            m = re.search(hits[0], text, re.I)
            if m:
                s = max(0, m.start() - 100)
                print(label, "snip:", text[s : s + 700].replace("\n", " | "))
    print()
