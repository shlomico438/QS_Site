"""Copy Auth emails onto medical_accounts after migrations/add_medical_accounts_email.sql."""

from __future__ import annotations

import os
import sys

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

load_dotenv(os.path.join(ROOT, ".env"))


def main() -> int:
    import siteapp  # noqa: F401  — wires medical_saas helpers
    from medical_saas import _medical_accounts_backfill_emails

    result = _medical_accounts_backfill_emails()
    print(
        "medical account emails: "
        f"total={result['total']} updated={result['updated']} "
        f"skipped={result['skipped']} missing={result['missing']}"
    )
    return 0 if int(result.get("missing") or 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
