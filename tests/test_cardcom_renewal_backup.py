import importlib.util
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[1]
LAMBDA_PATH = ROOT / "scripts" / "aws" / "cardcom_renewal_lambda.py"


def _load_lambda():
    spec = importlib.util.spec_from_file_location("cardcom_renewal_lambda", LAMBDA_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lambda_mod = _load_lambda()


class BackupHelperTests(unittest.TestCase):
    def test_parse_db_url_decodes_password_and_requires_ssl(self):
        parsed = lambda_mod.parse_db_url(
            "postgresql://postgres.abc:p%40ss%3Aword@aws-0-eu-central-1.pooler.supabase.com:5432/postgres"
        )
        self.assertEqual(parsed["host"], "aws-0-eu-central-1.pooler.supabase.com")
        self.assertEqual(parsed["port"], "5432")
        self.assertEqual(parsed["user"], "postgres.abc")
        self.assertEqual(parsed["password"], "p@ss:word")
        self.assertEqual(parsed["database"], "postgres")
        self.assertEqual(parsed["sslmode"], "require")

    def test_parse_db_url_rejects_non_postgres(self):
        with self.assertRaises(RuntimeError):
            lambda_mod.parse_db_url("https://example.supabase.co")

    def test_backup_object_key_uses_utc_date_prefix(self):
        when = datetime(2026, 12, 24, 10, 45, 1, tzinfo=timezone.utc)
        key = lambda_mod.backup_object_key("supabase", when)
        self.assertEqual(key, "supabase/2026/12/24/quickscribe-20261224T104501Z.dump")

    def test_expired_backup_keys_keeps_recent_objects(self):
        now = datetime(2026, 12, 24, tzinfo=timezone.utc)
        cutoff = now - timedelta(days=30)
        objects = [
            {"Key": "supabase/2026/11/20/old.dump", "LastModified": now - timedelta(days=34)},
            {"Key": "supabase/2026/12/20/keep.dump", "LastModified": now - timedelta(days=4)},
            {"Key": "other/old.dump", "LastModified": now - timedelta(days=40)},
        ]
        expired = lambda_mod.expired_backup_keys(objects, cutoff, "supabase")
        self.assertEqual(expired, ["supabase/2026/11/20/old.dump"])

    def test_redact_hides_password(self):
        text = lambda_mod._redact("failed password=secret-value", "secret-value")
        self.assertNotIn("secret-value", text)
        self.assertIn("***", text)


class HandlerFlowTests(unittest.TestCase):
    def test_daily_event_runs_renewals_then_backup(self):
        with patch.object(lambda_mod, "_run_renewals", return_value=[{"ok": True}]) as renew, patch.object(
            lambda_mod, "backup_supabase_db", return_value={"ok": True, "key": "k"}
        ) as backup:
            result = lambda_mod.handler({"limit": 50}, None)
        renew.assert_called_once()
        backup.assert_called_once()
        self.assertTrue(result["ok"])
        self.assertEqual(result["backup"]["key"], "k")

    def test_backup_action_skips_renewals(self):
        with patch.object(lambda_mod, "_run_renewals") as renew, patch.object(
            lambda_mod, "backup_supabase_db", return_value={"ok": True, "key": "k"}
        ) as backup:
            result = lambda_mod.handler({"action": "backup"}, None)
        renew.assert_not_called()
        backup.assert_called_once()
        self.assertEqual(result["results"], [])

    def test_renewal_failure_still_attempts_backup(self):
        with patch.object(lambda_mod, "_run_renewals", side_effect=RuntimeError("charge failed")), patch.object(
            lambda_mod, "backup_supabase_db", return_value={"ok": True}
        ) as backup:
            with self.assertRaises(RuntimeError) as raised:
                lambda_mod.handler({}, None)
        backup.assert_called_once()
        self.assertIn("charge failed", str(raised.exception))

    def test_missing_db_url_fails_backup(self):
        env = {
            "SECRET_ID": "",
            "SUPABASE_DB_URL": "",
            "DATABASE_URL": "",
        }
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("SUPABASE_DB_URL", None)
            os.environ.pop("DATABASE_URL", None)
            with self.assertRaises(RuntimeError) as raised:
                lambda_mod._db_url()
        self.assertIn("SUPABASE_DB_URL", str(raised.exception))

    def test_db_url_reads_environment_before_secret(self):
        with patch.dict(os.environ, {"SUPABASE_DB_URL": "postgresql://u:p@host/postgres"}, clear=False):
            self.assertEqual(lambda_mod._db_url(), "postgresql://u:p@host/postgres")


if __name__ == "__main__":
    unittest.main()
