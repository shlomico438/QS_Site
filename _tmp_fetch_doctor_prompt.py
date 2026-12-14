# -*- coding: utf-8 -*-
import json
import os
import urllib.parse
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
    "User-Agent": "QuickScribeSite/1.0",
}

def get(path):
    req = urllib.request.Request(f"{base}{path}", headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)

# profiles
profiles = get(
    "/rest/v1/doctor_prompt_profiles"
    f"?user_id=eq.{uid}&select=*"
)
Path("_tmp_doctor_job/profiles.json").write_text(
    json.dumps(profiles, ensure_ascii=False, indent=2), encoding="utf-8"
)
print("profiles", len(profiles))
for p in profiles:
    print(
        "profile",
        {k: p.get(k) for k in p if k not in ("active_prompt", "candidate_prompt", "gold_example")},
    )
    for field in ("active_prompt", "candidate_prompt", "gold_example"):
        text = str(p.get(field) or "")
        print(field, "chars", len(text))
        if text:
            Path(f"_tmp_doctor_job/{field}.txt").write_text(text, encoding="utf-8")
            low = text.lower()
            for needle in ("emg", "ncs", "מספר", "numeric", "measurement", "latency", "עזר", "בדיק"):
                if needle in low or needle in text:
                    print("  hit", needle)

# user specialty
users = get(f"/rest/v1/users?id=eq.{uid}&select=*")
if not users:
    # try profiles table
    for table in ("profiles", "medical_users", "user_profiles", "accounts"):
        try:
            users = get(f"/rest/v1/{table}?id=eq.{uid}&select=*")
            if users:
                print("table", table)
                break
        except Exception as e:
            print("skip", table, type(e).__name__)
Path("_tmp_doctor_job/user.json").write_text(
    json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8"
)
print("user rows", len(users) if isinstance(users, list) else type(users))
if isinstance(users, list) and users:
    u = users[0]
    print("user keys", sorted(u.keys())[:40])
    for k, v in u.items():
        if any(x in k.lower() for x in ("special", "prompt", "medical", "profession", "field")):
            print(k, ":", str(v)[:200])
