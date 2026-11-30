import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import claude_usage_proxy as proxy
from status_model import StatusStore
from usage_sync import UsageMerger


class StatusHttpApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proxy.AUTH_TOKEN = "test-secret"
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), proxy.Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        proxy._status = StatusStore(activity_ttl=600, terminal_ttl=60)
        proxy._merger = UsageMerger()
        proxy._pushed_usage = {}

    def request(self, path, payload=None, authorized=True):
        body = None if payload is None else json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if authorized:
            headers["Authorization"] = "Bearer test-secret"
        request = urllib.request.Request(
            self.base + path, data=body,
            method="POST" if payload is not None else "GET", headers=headers)
        with urllib.request.urlopen(request, timeout=2) as response:
            return response.status, json.load(response)

    def test_status_requires_bearer_token(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.request("/status", authorized=False)
        self.assertEqual(caught.exception.code, 401)

    def test_state_round_trip(self):
        status, _ = self.request("/state", {
            "v": 1, "sessionId": "hash", "project": "demo",
            "event": "tool_start", "tool": "Read", "target": "src/main.cpp",
        })
        self.assertEqual(status, 200)
        _, result = self.request("/status")
        self.assertEqual(result["state"], "working")
        self.assertEqual(result["project"], "demo")
        self.assertEqual(result["target"], "src/main.cpp")

    def test_legacy_event_compatibility(self):
        _, result = self.request("/state?event=start", {})
        self.assertEqual(result["status"]["state"], "thinking")

    def test_metrics_round_trip_does_not_change_state_revision(self):
        _, started = self.request("/state", {
            "event": "prompt", "sessionId": "hash", "project": "demo",
        })
        _, metrics = self.request("/state", {
            "event": "metrics", "sessionId": "hash", "project": "demo",
            "model": "Opus 4.6", "contextTokens": 42840,
            "contextWindow": 200000, "contextPct": 21,
        })
        self.assertEqual(started["status"]["revision"], metrics["status"]["revision"])
        self.assertEqual("thinking", metrics["status"]["state"])
        _, result = self.request("/status")
        self.assertEqual("Opus 4.6", result["model"])
        self.assertEqual(42840, result["contextTokens"])

    def test_pushed_usage_replaces_stale_zero_during_oauth_backoff(self):
        now = time.time()
        cache = {
            "body": proxy.normalize({"five_hour": {"utilization": 0},
                                     "seven_day": {"utilization": 5}}),
            "ts": now, "fetched_ts": now - 900,
            "retry_after": now + 600, "stale": True,
        }
        payload = {"event": "metrics", "sessionId": "hash", "rateLimits": {
            "observedAt": now, "fiveHour": {"usedPercentage": 100, "resetsAt": now + 60},
        }}
        with patch.object(proxy, "_cache", cache), \
             patch.object(proxy, "reload_credentials_if_changed", return_value=False), \
             patch.object(proxy, "_fetch_upstream") as fetch:
            self.request("/state", payload)
            _, result = self.request("/usage?force=1")
            self.assertEqual(100, result["fiveHour"]["utilization"])
            self.assertEqual("statusline", result["fiveHour"]["source"])
            self.assertFalse(result["fiveHour"]["stale"])
            self.assertEqual(5, result["sevenDay"]["utilization"])
            self.assertTrue(result["stale"])
            fetch.assert_not_called()

            payload["rateLimits"]["observedAt"] = now - 5
            payload["rateLimits"]["fiveHour"]["usedPercentage"] = 0
            self.request("/state", payload)
            _, result = self.request("/usage")
            self.assertEqual(100, result["fiveHour"]["utilization"])

            with patch.object(proxy.time, "time", return_value=now + 61):
                _, result = self.request("/usage")
                self.assertFalse(result["fiveHour"]["available"])

    def test_partial_push_survives_cold_start_backoff(self):
        now = time.time()
        cache = {"body": None, "ts": now, "retry_after": now + 600, "stale": True}
        with patch.object(proxy, "_cache", cache):
            self.request("/state", {"event": "metrics", "rateLimits": {
                "observedAt": now, "fiveHour": {"usedPercentage": 0},
                "sevenDay": {"usedPercentage": True},
            }})
            _, result = self.request("/usage")
            self.assertTrue(result["fiveHour"]["available"])
            self.assertEqual(0, result["fiveHour"]["utilization"])
            self.assertFalse(result["sevenDay"]["available"])
            self.assertFalse(result["stale"])


if __name__ == "__main__":
    unittest.main()
