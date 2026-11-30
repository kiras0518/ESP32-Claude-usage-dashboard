import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import claude_usage_proxy as proxy
from usage_sync import UsageMerger


class CredentialReloadTests(unittest.TestCase):
    def setUp(self):
        self.original_file = proxy.CREDENTIALS_FILE
        self.original_source = proxy.CREDENTIALS_SOURCE
        # File-mode tests: never fall through to the real macOS Keychain.
        proxy.CREDENTIALS_SOURCE = "file"
        self.original_static = proxy.STATIC_TOKEN
        self.original_cache = proxy._oauth_cache
        self.original_usage_cache = proxy._cache
        proxy.STATIC_TOKEN = ""
        proxy._oauth_cache = {"data": None, "refresh_after": 9999999999.0, "signature": None}
        proxy._cache = {"body": None, "ts": 99.0, "retry_after": 9999999999.0,
                        "stale": True, "last_error": None}

    def tearDown(self):
        proxy.CREDENTIALS_FILE = self.original_file
        proxy.CREDENTIALS_SOURCE = self.original_source
        proxy.STATIC_TOKEN = self.original_static
        proxy._oauth_cache = self.original_cache
        proxy._cache = self.original_usage_cache

    def test_external_token_change_clears_both_backoffs(self):
        with tempfile.TemporaryDirectory() as directory:
            future = int(time.time() * 1000) + 24 * 3600 * 1000
            path = Path(directory) / "credentials.json"
            path.write_text(json.dumps({"claudeAiOauth": {
                "accessToken": "old", "expiresAt": future,
            }}))
            proxy.CREDENTIALS_FILE = path
            proxy.get_access_token()

            replacement = path.with_suffix(".new")
            replacement.write_text(json.dumps({"claudeAiOauth": {
                "accessToken": "new", "expiresAt": future + 1000,
            }}))
            os.replace(replacement, path)

            self.assertTrue(proxy.reload_credentials_if_changed())
            self.assertEqual("new", proxy._oauth_cache["data"]["claudeAiOauth"]["accessToken"])
            self.assertEqual(0.0, proxy._oauth_cache["refresh_after"])
            self.assertEqual(0.0, proxy._cache["retry_after"])
            self.assertEqual(0.0, proxy._cache["ts"])

    def test_partial_credentials_file_keeps_memory_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials.json"
            path.write_text(json.dumps({"claudeAiOauth": {
                "accessToken": "old",
                "expiresAt": int(time.time() * 1000) + 24 * 3600 * 1000,
            }}))
            proxy.CREDENTIALS_FILE = path
            proxy.get_access_token()
            path.write_text("{")

            self.assertFalse(proxy.reload_credentials_if_changed())
            self.assertEqual("old", proxy._oauth_cache["data"]["claudeAiOauth"]["accessToken"])


class SingleFlightTests(unittest.TestCase):
    def test_concurrent_refresh_callers_share_one_request(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def blocked_usage(force=False):
            calls.append(force)
            entered.set()
            release.wait(2)
            proxy._cache["stale"] = False
            return {}

        old_inflight = proxy._refresh_inflight
        old_started = proxy._last_fetch_started
        old_cache = proxy._cache
        proxy._refresh_inflight = False
        proxy._last_fetch_started = 0
        proxy._cache = {"body": None, "ts": 0.0, "retry_after": 0.0,
                        "stale": False, "last_error": None}
        try:
            with mock.patch.object(proxy, "reload_credentials_if_changed", return_value=False), \
                 mock.patch.object(proxy, "MIN_FETCH_SECONDS", 0), \
                 mock.patch.object(proxy, "get_usage", side_effect=blocked_usage):
                callers = [threading.Thread(target=proxy.request_refresh) for _ in range(3)]
                for caller in callers:
                    caller.start()
                self.assertTrue(entered.wait(1))
                for caller in callers:
                    caller.join(1)
                self.assertEqual(1, len(calls))
                release.set()
                deadline = time.time() + 2
                while proxy._refresh_inflight and time.time() < deadline:
                    time.sleep(0.01)
                self.assertFalse(proxy._refresh_inflight)
        finally:
            release.set()
            proxy._refresh_inflight = old_inflight
            proxy._last_fetch_started = old_started
            proxy._cache = old_cache

    def test_force_wait_is_bounded_and_returns_stale_last_good(self):
        now = time.time()
        merger = UsageMerger()
        merger.accept("fiveHour", 42, None, now, "oauth", now)
        entered = threading.Event()
        release = threading.Event()

        def blocked_usage(force=False):
            entered.set()
            release.wait(1)
            return {}

        old_inflight = proxy._refresh_inflight
        old_started = proxy._last_fetch_started
        old_cache = proxy._cache
        proxy._refresh_inflight = False
        proxy._last_fetch_started = 0
        proxy._cache = {"body": None, "ts": 0.0, "retry_after": 0.0,
                        "stale": False, "last_error": None}
        try:
            with mock.patch.object(proxy, "_merger", merger), \
                 mock.patch.object(proxy, "reload_credentials_if_changed", return_value=False), \
                 mock.patch.object(proxy, "MIN_FETCH_SECONDS", 0), \
                 mock.patch.object(proxy, "REFRESH_WAIT_SECONDS", 0.05), \
                 mock.patch.object(proxy, "get_usage", side_effect=blocked_usage):
                started = time.monotonic()
                body = proxy.get_dashboard_usage(force=True)
                elapsed = time.monotonic() - started
                self.assertTrue(entered.is_set())
                self.assertLess(elapsed, 0.2)
                self.assertTrue(body["stale"])
                self.assertTrue(body["fiveHour"]["stale"])
        finally:
            release.set()
            deadline = time.time() + 1
            while proxy._refresh_inflight and time.time() < deadline:
                time.sleep(0.01)
            proxy._refresh_inflight = old_inflight
            proxy._last_fetch_started = old_started
            proxy._cache = old_cache


class UsageContractTests(unittest.TestCase):
    def test_response_keeps_legacy_fields_and_adds_freshness(self):
        now = time.time()
        merger = UsageMerger()
        merger.accept("fiveHour", 12, now + 1000, now - 5, "oauth", now)
        merger.accept("sevenDay", 34, None, now - 3, "statusline", now)
        with mock.patch.object(proxy, "_merger", merger), \
             mock.patch.object(proxy, "_cache", {
                 "body": None, "ts": now, "retry_after": 0, "stale": False,
             }), mock.patch.object(proxy, "request_refresh") as refresh:
            body = proxy.get_dashboard_usage()
            refresh.assert_not_called()
        for key in ("valid", "fiveHour", "sevenDay", "sevenDayOpus", "fetchedAt",
                    "stale", "nextRefreshSec"):
            self.assertIn(key, body)
        self.assertEqual("oauth", body["fiveHour"]["source"])
        self.assertIn("dataAgeSec", body["fiveHour"])
        self.assertIn("refreshState", body)
        self.assertIn("lastRefreshError", body)

    def test_statusline_makes_data_ready_without_bypassing_oauth_backoff(self):
        now = time.time()
        merger = UsageMerger()
        cache = {"body": None, "ts": now, "retry_after": now + 600,
                 "stale": True, "last_error": {"category": "http", "status": 429}}
        old_refresh_state = dict(proxy._refresh_state)
        with mock.patch.object(proxy, "_merger", merger), \
             mock.patch.object(proxy, "_cache", cache), \
             mock.patch.object(proxy, "_pushed_usage", {}):
            proxy._refresh_state["state"] = "backoff"
            proxy._record_pushed_usage({
                "observedAt": now,
                "fiveHour": {"usedPercentage": 7},
            }, now)
            body = proxy.get_dashboard_usage()
        proxy._refresh_state.update(old_refresh_state)
        self.assertEqual("ready", body["refreshState"])
        self.assertGreater(body["nextRefreshSec"], 0)
        self.assertEqual(now + 600, cache["retry_after"])


if __name__ == "__main__":
    unittest.main()
