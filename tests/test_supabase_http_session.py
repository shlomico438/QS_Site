"""Supabase HTTP sessions must stay usable after OS-thread callbacks."""

from __future__ import annotations

import os
import threading
import unittest
from unittest.mock import patch

import siteapp


class SupabaseHttpSessionTests(unittest.TestCase):
    def test_session_is_not_shared_across_threads(self):
        main = siteapp._supabase_http_session_get()
        other = {}

        def _run():
            other["session"] = siteapp._supabase_http_session_get()

        worker = threading.Thread(target=_run)
        worker.start()
        worker.join(timeout=5)
        self.assertIn("session", other)
        self.assertIsNot(main, other["session"])

    def test_auth_retries_destroyed_loop(self):
        calls = {"n": 0}

        class _Resp:
            status_code = 200
            text = "{}"

            def json(self):
                return {"id": "user-1"}

        def _fake_request(*_args, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("operation on destroyed loop")
            return _Resp()

        with patch.dict(
            os.environ,
            {
                "SUPABASE_URL": "https://example.supabase.co",
                "SUPABASE_SERVICE_ROLE_KEY": "service-role-test",
            },
            clear=False,
        ), patch.object(siteapp, "_supabase_http_request", side_effect=_fake_request), \
             siteapp.app.test_request_context(headers={"Authorization": "Bearer tok"}):
            uid = siteapp._supabase_user_id_from_request()
        self.assertEqual(uid, "user-1")
        self.assertEqual(calls["n"], 2)


if __name__ == "__main__":
    unittest.main()
