# -*- coding: utf-8 -*-
import json
import os
import re
from pathlib import Path

import boto3
from botocore.config import Config

for line in Path(".env").read_text(encoding="utf-8").splitlines():
    if not line.strip() or line.strip().startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    k = k.strip()
    v = v.strip().strip('"').strip("'")
    if k.startswith("AWS_") or k.startswith("MEDICAL_") or k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        os.environ[k] = v

job = json.loads(Path("_tmp_doctor_job/job_0.json").read_text(encoding="utf-8"))
key = job["result_s3_key"]
print("key", key)

region = (os.environ.get("MEDICAL_S3_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "il-central-1").strip()
buckets = []
for name in (
    "MEDICAL_S3_BUCKET",
    "MEDICAL_AUDIO_S3_BUCKET",
    "MEDICAL_S3_LEGACY_BUCKET",
):
    b = (os.environ.get(name) or "").strip()
    if b and b not in buckets:
        buckets.append(b)
if not buckets:
    buckets = ["quickscribe-hippa-backet"]
print("buckets", buckets, "region", region)

session = boto3.session.Session(
    aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID"),
    aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY"),
    region_name=region,
)
client = session.client("s3", config=Config(signature_version="s3v4"))

obj = None
used = None
for b in buckets:
    try:
        obj = client.get_object(Bucket=b, Key=key)
        used = b
        break
    except Exception as e:
        print("miss", b, type(e).__name__, str(e)[:120])

if obj is None:
    # try eu legacy region
    for b in buckets:
        try:
            c2 = session.client("s3", region_name="eu-north-1", config=Config(signature_version="s3v4"))
            obj = c2.get_object(Bucket=b, Key=key)
            used = b + "@eu-north-1"
            break
        except Exception as e:
            print("miss eu", b, type(e).__name__, str(e)[:120])

if obj is None:
    raise SystemExit("not found")

raw = obj["Body"].read()
print("bucket", used, "bytes", len(raw))
data = json.loads(raw)
Path("_tmp_doctor_job/result_0.json").write_text(
    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
)
print("top keys", sorted(data.keys())[:40])

def find_text(d, path=""):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from find_text(v, f"{path}.{k}" if path else k)
    elif isinstance(d, str) and len(d) > 40:
        yield path, d

texts = list(find_text(data))
print("text fields", [(p, len(t)) for p, t in texts])

for p, t in texts:
    hits = [pat for pat in ("EMG", "median", "Milan", "Mutter", "מדיאן", "ms", "m/s", "latency", "amplitude", "מספר") if re.search(pat, t, re.I)]
    print("---", p, "hits", hits)
    if hits or "examination" in p or "clean" in p or "transcript" in p:
        # print number-looking snippets
        for m in re.finditer(r".{0,40}\d+(?:\.\d+)?\s*(?:ms|m/s|μV|uV|mV|%|מ\"?ג).{0,40}", t, re.I):
            print(" NUM:", m.group(0).replace("\n", " "))
        if "EMG" in t or "median" in t.lower() or "מדיאן" in t:
            m = re.search(r"EMG|median|מדיאן", t, re.I)
            s = max(0, m.start() - 80)
            print(" SNIP:", t[s : s + 900].replace("\n", " | "))
