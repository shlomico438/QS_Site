"""EventBridge target: charge due Cardcom tokens and back up Supabase.

Daily schedule:
  1. POST Unlimited and Medical renewal URLs
  2. pg_dump the Supabase database into S3

The billing secret and database URL are read at runtime from the
environment or from SSM / Secrets Manager. They are never logged.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# Regular Unlimited renewals (existing).
DEFAULT_RENEWAL_URL = "https://www.getquickscribe.com/api/cardcom/run-renewals"
# Medical plan + overage renewals (same cron secret).
DEFAULT_MEDICAL_RENEWAL_URL = (
    "https://www.getquickscribe.com/api/medical/cardcom/run-renewals"
)
DEFAULT_BACKUP_BUCKET = "quickscribe-db-backup"
DEFAULT_BACKUP_PREFIX = "supabase"
DEFAULT_BACKUP_RETENTION_DAYS = 30
DB_URL_KEYS = ("SUPABASE_DB_URL", "DATABASE_URL")


def _secret_source() -> tuple[str, str]:
    source = (os.environ.get("SECRET_SOURCE") or "ssm").strip().lower()
    secret_id = (os.environ.get("SECRET_ID") or "").strip()
    if not secret_id:
        raise RuntimeError("SECRET_ID is not set")
    return source, secret_id


def _load_secret_raw() -> str:
    source, secret_id = _secret_source()
    if source == "secretsmanager":
        import boto3

        client = boto3.client("secretsmanager")
        value = client.get_secret_value(SecretId=secret_id).get("SecretString") or ""
    else:
        import boto3

        client = boto3.client("ssm")
        value = client.get_parameter(Name=secret_id, WithDecryption=True)["Parameter"]["Value"]
    value = str(value or "").strip()
    if not value:
        raise RuntimeError("Billing secret is empty")
    return value


def _secret_json(raw: str):
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _secret() -> str:
    value = _load_secret_raw()
    json_key = (os.environ.get("SECRET_JSON_KEY") or "").strip()
    if json_key:
        parsed = _secret_json(value)
        if parsed is None:
            raise RuntimeError("Billing secret is not JSON")
        if not str(parsed.get(json_key) or "").strip():
            raise RuntimeError("Billing secret JSON is missing the expected key")
        value = str(parsed[json_key]).strip()
    if not value:
        raise RuntimeError("Billing secret is empty")
    return value


def _db_url() -> str:
    for key in DB_URL_KEYS:
        env_val = (os.environ.get(key) or "").strip()
        if env_val:
            return env_val
    try:
        raw = _load_secret_raw()
    except RuntimeError as exc:
        raise RuntimeError("SUPABASE_DB_URL is not set") from exc
    parsed = _secret_json(raw)
    if parsed:
        for key in DB_URL_KEYS:
            val = str(parsed.get(key) or "").strip()
            if val:
                return val
    raise RuntimeError("SUPABASE_DB_URL is not set")


def _post_renewals(url: str, secret: str, limit: int) -> dict:
    payload = json.dumps({"limit": limit}).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            # Regular endpoint accepts either header; medical expects Medical.
            "X-Billing-Secret": secret,
            "X-Medical-Billing-Secret": secret,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=170) as response:
            body = response.read().decode("utf-8", errors="replace")[:2000]
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"renewal HTTP {exc.code} url={url}: {detail}") from exc
    if status != 200:
        raise RuntimeError(f"renewal HTTP {status} url={url}: {body[:500]}")
    print(f"cardcom renewal ok status={status} url={url} bytes={len(body)}")
    return {"ok": True, "status": status, "url": url, "bytes": len(body)}


def _run_renewals(event) -> list:
    regular_url = (os.environ.get("RENEWAL_URL") or DEFAULT_RENEWAL_URL).strip()
    medical_url = (
        os.environ.get("MEDICAL_RENEWAL_URL") or DEFAULT_MEDICAL_RENEWAL_URL
    ).strip()
    if not regular_url:
        raise RuntimeError("RENEWAL_URL is not set")
    try:
        limit = int((event or {}).get("limit") or 50)
    except (TypeError, ValueError):
        limit = 50
    limit = max(1, min(200, limit))
    secret = _secret()
    results = []
    errors = []
    for url in (regular_url, medical_url):
        if not url:
            continue
        try:
            results.append(_post_renewals(url, secret, limit))
        except Exception as exc:
            print(f"cardcom renewal failed url={url}: {exc}")
            errors.append({"url": url, "error": str(exc)})
    if errors and not results:
        raise RuntimeError(errors[0]["error"])
    if errors:
        # One path failed after the other succeeded — surface for CloudWatch alarms.
        raise RuntimeError(
            "partial renewal failure: "
            + "; ".join(f"{row['url']}: {row['error']}" for row in errors)
        )
    return results


def _pg_dump_bin() -> str:
    candidates = [
        (os.environ.get("PG_DUMP_PATH") or "").strip(),
        "/opt/bin/pg_dump",
        "/usr/bin/pg_dump",
        "pg_dump",
    ]
    for path in candidates:
        if not path:
            continue
        if path == "pg_dump" or os.path.isfile(path):
            return path
    raise RuntimeError("pg_dump is not available")


def parse_db_url(db_url: str) -> dict:
    parsed = urllib.parse.urlparse(db_url)
    if parsed.scheme not in ("postgres", "postgresql"):
        raise RuntimeError("Database URL must be a postgres URL")
    host = (parsed.hostname or "").strip()
    user = urllib.parse.unquote(parsed.username or "")
    password = urllib.parse.unquote(parsed.password or "")
    database = urllib.parse.unquote((parsed.path or "/postgres").lstrip("/")) or "postgres"
    if not host or not user:
        raise RuntimeError("Database URL is missing host or user")
    query = urllib.parse.parse_qs(parsed.query or "")
    sslmode = (query.get("sslmode") or ["require"])[0] or "require"
    return {
        "host": host,
        "port": str(parsed.port or 5432),
        "user": user,
        "password": password,
        "database": database,
        "sslmode": sslmode,
    }


def _pg_env(db_url: str) -> dict:
    parsed = parse_db_url(db_url)
    env = os.environ.copy()
    env["PGHOST"] = parsed["host"]
    env["PGPORT"] = parsed["port"]
    env["PGUSER"] = parsed["user"]
    env["PGPASSWORD"] = parsed["password"]
    env["PGDATABASE"] = parsed["database"]
    env["PGSSLMODE"] = parsed["sslmode"]
    lib_dir = "/opt/lib"
    if os.path.isdir(lib_dir):
        current = env.get("LD_LIBRARY_PATH") or ""
        env["LD_LIBRARY_PATH"] = lib_dir if not current else f"{lib_dir}:{current}"
    return env


def _redact(text: str, password: str) -> str:
    cleaned = str(text or "")
    if password:
        cleaned = cleaned.replace(password, "***")
        encoded = urllib.parse.quote(password, safe="")
        if encoded and encoded != password:
            cleaned = cleaned.replace(encoded, "***")
    return cleaned


def backup_object_key(prefix: str, when: datetime | None = None) -> str:
    stamp = (when or datetime.now(timezone.utc)).astimezone(timezone.utc)
    folder = stamp.strftime("%Y/%m/%d")
    name = stamp.strftime("quickscribe-%Y%m%dT%H%M%SZ.dump")
    clean_prefix = (prefix or DEFAULT_BACKUP_PREFIX).strip().strip("/")
    return f"{clean_prefix}/{folder}/{name}" if clean_prefix else f"{folder}/{name}"


def expired_backup_keys(objects: list, cutoff: datetime, prefix: str) -> list[str]:
    clean_prefix = (prefix or "").strip().strip("/")
    expired = []
    for item in objects or []:
        key = str(item.get("Key") or "")
        if clean_prefix and not (key == clean_prefix or key.startswith(clean_prefix + "/")):
            continue
        modified = item.get("LastModified")
        if not isinstance(modified, datetime):
            continue
        if modified.tzinfo is None:
            modified = modified.replace(tzinfo=timezone.utc)
        if modified < cutoff:
            expired.append(key)
    return expired


def _backup_settings() -> dict:
    bucket = (os.environ.get("BACKUP_BUCKET") or DEFAULT_BACKUP_BUCKET).strip()
    prefix = (os.environ.get("BACKUP_PREFIX") or DEFAULT_BACKUP_PREFIX).strip().strip("/")
    try:
        retention = int(os.environ.get("BACKUP_RETENTION_DAYS") or DEFAULT_BACKUP_RETENTION_DAYS)
    except (TypeError, ValueError):
        retention = DEFAULT_BACKUP_RETENTION_DAYS
    retention = max(1, min(365, retention))
    if not bucket:
        raise RuntimeError("BACKUP_BUCKET is not set")
    return {"bucket": bucket, "prefix": prefix, "retention_days": retention}


def _dump_timeout_seconds(context) -> int:
    remaining_ms = None
    getter = getattr(context, "get_remaining_time_in_millis", None)
    if callable(getter):
        try:
            remaining_ms = int(getter())
        except (TypeError, ValueError):
            remaining_ms = None
    if remaining_ms is None:
        return 800
    # Leave time to upload and delete expired objects.
    return max(30, min(840, (remaining_ms // 1000) - 40))


def _list_backup_objects(s3, bucket: str, prefix: str) -> list:
    objects = []
    token = None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": f"{prefix}/" if prefix else ""}
        if token:
            kwargs["ContinuationToken"] = token
        page = s3.list_objects_v2(**kwargs)
        objects.extend(page.get("Contents") or [])
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
        if not token:
            break
    return objects


def _delete_expired_backups(s3, bucket: str, prefix: str, retention_days: int) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    expired = expired_backup_keys(_list_backup_objects(s3, bucket, prefix), cutoff, prefix)
    deleted = 0
    for index in range(0, len(expired), 1000):
        chunk = expired[index : index + 1000]
        if not chunk:
            continue
        s3.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": key} for key in chunk], "Quiet": True},
        )
        deleted += len(chunk)
    return deleted


def backup_supabase_db(context=None) -> dict:
    settings = _backup_settings()
    db_url = _db_url()
    parsed = parse_db_url(db_url)
    pg_dump = _pg_dump_bin()
    when = datetime.now(timezone.utc)
    key = backup_object_key(settings["prefix"], when)
    local_path = os.path.join("/tmp", os.path.basename(key))
    env = _pg_env(db_url)
    timeout = _dump_timeout_seconds(context)
    print(
        "supabase backup start "
        f"host={parsed['host']} db={parsed['database']} bucket={settings['bucket']} key={key}"
    )
    try:
        completed = subprocess.run(
            [
                pg_dump,
                "--format=custom",
                "--compress=6",
                "--no-owner",
                "--no-acl",
                "--file",
                local_path,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("pg_dump timed out") from exc
    if completed.returncode != 0:
        detail = _redact((completed.stderr or completed.stdout or "")[:800], parsed["password"])
        raise RuntimeError(f"pg_dump failed rc={completed.returncode}: {detail}")
    if not os.path.isfile(local_path) or os.path.getsize(local_path) <= 0:
        raise RuntimeError("pg_dump produced an empty file")
    size = os.path.getsize(local_path)
    import boto3

    s3 = boto3.client("s3")
    s3.upload_file(
        local_path,
        settings["bucket"],
        key,
        ExtraArgs={
            "ServerSideEncryption": "AES256",
            "ContentType": "application/octet-stream",
        },
    )
    deleted = _delete_expired_backups(
        s3, settings["bucket"], settings["prefix"], settings["retention_days"]
    )
    try:
        os.remove(local_path)
    except OSError:
        pass
    print(
        "supabase backup ok "
        f"bucket={settings['bucket']} key={key} bytes={size} expired_deleted={deleted}"
    )
    return {
        "ok": True,
        "bucket": settings["bucket"],
        "key": key,
        "bytes": size,
        "retention_days": settings["retention_days"],
        "expired_deleted": deleted,
    }


def handler(event, context):
    event = event or {}
    action = str(event.get("action") or "").strip().lower()
    backup_only = action == "backup"
    skip_backup = bool(event.get("skip_backup")) and not backup_only

    results = []
    renewal_error = None
    if not backup_only:
        try:
            results = _run_renewals(event)
        except Exception as exc:
            renewal_error = exc

    backup_result = None
    backup_error = None
    if not skip_backup:
        try:
            backup_result = backup_supabase_db(context)
        except Exception as exc:
            backup_error = exc
            print(f"supabase backup failed: {exc}")

    if renewal_error and backup_error:
        raise RuntimeError(f"{renewal_error}; backup: {backup_error}")
    if renewal_error:
        raise renewal_error
    if backup_error:
        raise backup_error
    payload = {"ok": True, "results": results}
    if backup_result:
        payload["backup"] = backup_result
    return payload
