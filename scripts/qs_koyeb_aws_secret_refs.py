"""Print AWS-related Koyeb env keys and secret.NAME refs only. No secret values."""
import json
import re
import subprocess
import sys

KOYEB = r"C:\Program Files (x86)\Koyeb\koyeb.exe"


def run(*args: str) -> str:
    p = subprocess.run(
        [KOYEB, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        check=False,
    )
    if p.returncode != 0:
        print(p.stderr[:500], file=sys.stderr)
        raise SystemExit(p.returncode or 1)
    return p.stdout


deps = json.loads(
    run(
        "deployments",
        "list",
        "--app",
        "allied-peggy",
        "--service",
        "allied-peggy/qs-site",
        "-o",
        "json",
    )
)
deps = deps if isinstance(deps, list) else deps.get("deployments", [])
healthy = next(d for d in deps if d.get("status") == "HEALTHY")
print("deployment", healthy["id"][:8], healthy.get("created_at"))
raw = run("deployments", "get", healthy["id"], "-o", "json")

keys = sorted(set(re.findall(r'"key"\s*:\s*"(AWS_[A-Z0-9_]+|R2_[A-Z0-9_]+)"', raw)))
for k in keys:
    print("env_key", k)

refs = sorted(
    {
        name
        for name in re.findall(r"\{\{\s*secret\.([^}\s]+)\s*\}\}", raw)
        if re.search(r"aws|r2|s3|transcribe|kms|access|secret", name, re.I)
    }
)
for name in refs:
    print("secret_ref", name)
