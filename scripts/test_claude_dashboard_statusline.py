import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


PATH = Path(__file__).with_name("claude-dashboard-statusline.py")
SPEC = importlib.util.spec_from_file_location("dashboard_statusline", PATH)
STATUSLINE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STATUSLINE)


class StatusLineTests(unittest.TestCase):
    def fixture(self):
        return {
            "session_id": "private-session",
            "cwd": "/work/demo",
            "model": {"id": "claude-opus-4-6-20261101", "display_name": "Claude Opus 4.6"},
            "context_window": {
                "total_input_tokens": 40000,
                "total_output_tokens": 2840,
                "context_window_size": 200000,
                "used_percentage": 21.4,
                "current_usage": {"private": "ignored"},
            },
            "cost": {"total_cost_usd": 9.99},
        }

    def test_normalize_emits_only_session_metrics(self):
        payload = STATUSLINE.normalize(self.fixture())
        self.assertEqual("metrics", payload["event"])
        self.assertEqual("Opus 4.6", payload["model"])
        self.assertEqual(42840, payload["contextTokens"])
        self.assertEqual(200000, payload["contextWindow"])
        self.assertEqual(21, payload["contextPct"])
        encoded = json.dumps(payload)
        self.assertNotIn("private-session", encoded)
        self.assertNotIn("cost", encoded)
        self.assertNotIn("current_usage", encoded)

    def test_missing_metrics_returns_none(self):
        self.assertIsNone(STATUSLINE.normalize({"session_id": "s"}))
        self.assertIsNone(STATUSLINE.normalize({"session_id": "s", "cwd": "/tmp/demo"}))

    def test_passthrough_preserves_streams_and_exit_code(self):
        child = (
            "import sys; data=sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(b'OUT:'+data); "
            "sys.stderr.buffer.write(b'ERR'); raise SystemExit(7)"
        )
        env = dict(os.environ)
        env.pop("CLAUDE_DASH_URL", None)
        result = subprocess.run(
            [sys.executable, str(PATH), "--", sys.executable, "-c", child],
            input=b'{"session_id":"s"}', capture_output=True, env=env, check=False)
        self.assertEqual(7, result.returncode)
        self.assertEqual(b'OUT:{"session_id":"s"}', result.stdout)
        self.assertEqual(b"ERR", result.stderr)

    def test_main_waits_for_metrics_send_to_finish(self):
        raw = json.dumps(self.fixture()).encode()
        sent = threading.Event()

        def delayed_send(payload):
            self.assertEqual("Opus 4.6", payload["model"])
            time.sleep(0.35)
            sent.set()

        started = time.monotonic()
        with mock.patch.object(STATUSLINE.sys, "stdin", SimpleNamespace(buffer=BytesIO(raw))), \
             mock.patch.object(STATUSLINE.sys, "argv", [str(PATH)]), \
             mock.patch.object(STATUSLINE, "_send", side_effect=delayed_send):
            self.assertEqual(0, STATUSLINE.main())

        self.assertTrue(sent.is_set())
        self.assertGreaterEqual(time.monotonic() - started, 0.3)

    def test_send_debug_output_is_sanitized(self):
        stderr = StringIO()
        environment = {
            "CLAUDE_DASH_URL": "https://private.example/usage",
            "CLAUDE_DASH_TOKEN": "SECRET",
            "CLAUDE_DASH_DEBUG": "1",
        }
        with mock.patch.dict(os.environ, environment, clear=True), \
             mock.patch.object(STATUSLINE.urllib.request, "urlopen",
                               side_effect=TimeoutError("SECRET private.example")), \
             mock.patch.object(STATUSLINE.sys, "stderr", stderr):
            STATUSLINE._send({"event": "metrics", "sessionId": "hash"})

        self.assertEqual("dashboard metrics send failed: TimeoutError\n", stderr.getvalue())
        self.assertNotIn("SECRET", stderr.getvalue())
        self.assertNotIn("private.example", stderr.getvalue())

    def test_main_abandons_stuck_send_after_deadline(self):
        raw = json.dumps(self.fixture()).encode()
        entered = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def stuck_send(_payload):
            entered.set()
            release.wait()
            finished.set()

        started = time.monotonic()
        try:
            with mock.patch.object(STATUSLINE.sys, "stdin", SimpleNamespace(buffer=BytesIO(raw))), \
                 mock.patch.object(STATUSLINE.sys, "argv", [str(PATH)]), \
                 mock.patch.object(STATUSLINE, "SEND_TIMEOUT", 0.05), \
                 mock.patch.object(STATUSLINE, "SEND_GRACE", 0.01), \
                 mock.patch.object(STATUSLINE, "_send", side_effect=stuck_send):
                self.assertEqual(0, STATUSLINE.main())
        finally:
            release.set()

        self.assertTrue(entered.is_set())
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertTrue(finished.wait(1))


if __name__ == "__main__":
    unittest.main()
