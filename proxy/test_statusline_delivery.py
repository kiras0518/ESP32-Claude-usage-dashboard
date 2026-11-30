import json
import os
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATUSLINE = ROOT / "scripts" / "claude-dashboard-statusline.py"


class DelayedStateHandler(BaseHTTPRequestHandler):
    request_path = None
    request_headers = None
    request_body = None
    received = threading.Event()

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        type(self).request_path = self.path
        type(self).request_headers = dict(self.headers)
        type(self).request_body = self.rfile.read(length)
        type(self).received.set()
        time.sleep(0.35)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, _format, *_args):
        pass


class StatusLineDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        DelayedStateHandler.request_path = None
        DelayedStateHandler.request_headers = None
        DelayedStateHandler.request_body = None
        DelayedStateHandler.received.clear()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), DelayedStateHandler)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=2)

    def test_delayed_delivery_completes_with_fast_passthrough(self):
        fixture = {
            "session_id": "private-session",
            "cwd": "/work/demo",
            "model": {
                "id": "claude-opus-4-6-20261101",
                "display_name": "Claude Opus 4.6",
            },
            "context_window": {
                "total_input_tokens": 40000,
                "total_output_tokens": 2840,
                "context_window_size": 200000,
                "used_percentage": 21.4,
                "current_usage": {"private": "ignored"},
            },
            "rate_limits": {
                "five_hour": {"used_percentage": 100, "resets_at": 1794970800},
                "seven_day": {"used_percentage": 0},
            },
            "cost": {"total_cost_usd": 9.99},
        }
        raw = json.dumps(fixture, separators=(",", ":")).encode()
        child = (
            "import sys; data=sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(b'OUT:'+data); "
            "sys.stderr.buffer.write(b'ERR'); raise SystemExit(7)"
        )
        env = dict(os.environ)
        env["CLAUDE_DASH_URL"] = (
            f"http://127.0.0.1:{self.server.server_address[1]}/usage"
        )
        env["CLAUDE_DASH_TOKEN"] = "SECRET"
        env.pop("CLAUDE_DASH_DEBUG", None)

        started = time.monotonic()
        result = subprocess.run(
            [sys.executable, str(STATUSLINE), "--", sys.executable, "-c", child],
            input=raw,
            capture_output=True,
            env=env,
            check=False,
            timeout=5,
        )
        elapsed = time.monotonic() - started

        self.assertEqual(7, result.returncode)
        self.assertEqual(b"OUT:" + raw, result.stdout)
        self.assertEqual(b"ERR", result.stderr)
        self.assertTrue(DelayedStateHandler.received.is_set())
        self.assertGreaterEqual(elapsed, 0.3)
        self.assertEqual("/state", DelayedStateHandler.request_path)
        self.assertEqual(
            "Bearer SECRET", DelayedStateHandler.request_headers["Authorization"]
        )

        payload = json.loads(DelayedStateHandler.request_body)
        self.assertEqual("metrics", payload["event"])
        self.assertEqual("Opus 4.6", payload["model"])
        self.assertEqual(42840, payload["contextTokens"])
        self.assertEqual({"usedPercentage": 100, "resetsAt": 1794970800},
                         payload["rateLimits"]["fiveHour"])
        self.assertEqual({"usedPercentage": 0}, payload["rateLimits"]["sevenDay"])
        self.assertGreater(payload["rateLimits"]["observedAt"], 0)
        encoded = json.dumps(payload)
        self.assertNotIn("private-session", encoded)
        self.assertNotIn("current_usage", encoded)
        self.assertNotIn("total_cost_usd", encoded)
        self.assertNotIn("SECRET", encoded)


if __name__ == "__main__":
    unittest.main()
