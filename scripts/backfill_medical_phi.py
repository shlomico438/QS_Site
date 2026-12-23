"""Encrypt leftover plaintext patient name/ID in jobs.metadata and strip those keys.

Requires MEDICAL_PHI_FERNET_KEY. Does not use a simulation-derived key, so a local
dev process cannot rewrite production ciphertext with a throwaway key.

Prints counts only. Never prints patient identifiers.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

load_dotenv(os.path.join(ROOT, ".env"))


def _is_medical_row(siteapp, row) -> bool:
    if siteapp._is_medical_s3_key(str((row or {}).get("input_s3_key") or "")):
        return True
    md = row.get("metadata") if isinstance((row or {}).get("metadata"), dict) else {}
    return bool(
        str(md.get("patient_name_enc") or "").strip()
        or str(md.get("patient_id_number_enc") or "").strip()
        or str(md.get("patient_name") or "").strip()
        or str(md.get("patient_id_number") or "").strip()
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill encrypted medical patient identifiers")
    parser.add_argument("--dry-run", action="store_true", help="Count rows without writing")
    parser.add_argument("--limit", type=int, default=0, help="Stop after this many medical rows (0 = all)")
    args = parser.parse_args()

    from medical_phi import (
        explicit_phi_key_configured,
        metadata_has_plaintext_phi,
        reset_phi_crypto_for_tests,
        seal_medical_metadata,
    )

    reset_phi_crypto_for_tests()
    if not explicit_phi_key_configured():
        print("MEDICAL_PHI_FERNET_KEY is missing or invalid; refusing to backfill")
        return 2

    import siteapp

    supabase_url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not supabase_url or not service_key:
        print("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY missing")
        return 2

    headers = siteapp._supabase_service_headers(service_key)
    scanned = 0
    medical = 0
    sealed = 0
    skipped = 0
    failed = 0
    offset = 0
    page = 500
    select = "id,input_s3_key,metadata"

    while True:
        url = (
            f"{supabase_url}/rest/v1/jobs"
            f"?select={select}&order=created_at.asc&limit={page}&offset={offset}"
        )
        r = siteapp._supabase_http_request("GET", url, headers=headers, timeout=30)
        if r.status_code != 200:
            print(f"jobs list failed HTTP {r.status_code}")
            return 1
        chunk = r.json() if r.content else []
        if not isinstance(chunk, list) or not chunk:
            break
        for row in chunk:
            if not isinstance(row, dict):
                continue
            scanned += 1
            if not _is_medical_row(siteapp, row):
                continue
            medical += 1
            md = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            display = str(md.get("display_name") or "").strip()
            original = str(md.get("original_filename") or "").strip()
            public = str(md.get("visit_date") or "").strip() or "ביקור"
            already_clean = (
                not metadata_has_plaintext_phi(md)
                and display in ("", public, "ביקור")
                and original in ("", public, "ביקור")
            )
            if already_clean:
                skipped += 1
                if args.limit and medical >= args.limit:
                    break
                continue
            try:
                next_md = seal_medical_metadata(md)
            except Exception:
                failed += 1
                continue
            if args.dry_run:
                sealed += 1
            else:
                from urllib.parse import quote
                patch_url = f"{supabase_url}/rest/v1/jobs?id=eq.{quote(str(row.get('id') or ''), safe='')}"
                payload = {
                    "metadata": next_md,
                    "updated_at": datetime.utcnow().isoformat() + "Z",
                }
                pr = siteapp._supabase_http_request(
                    "PATCH",
                    patch_url,
                    json=payload,
                    headers={**headers, "Prefer": "return=minimal"},
                    timeout=20,
                )
                if pr.status_code in (200, 204):
                    sealed += 1
                else:
                    failed += 1
            if args.limit and medical >= args.limit:
                break
        if args.limit and medical >= args.limit:
            break
        if len(chunk) < page:
            break
        offset += page

    print(
        "medical PHI backfill: "
        f"scanned={scanned} medical={medical} sealed={sealed} "
        f"skipped={skipped} failed={failed} dry_run={int(bool(args.dry_run))}"
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
