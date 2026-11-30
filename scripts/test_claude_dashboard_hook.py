import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path


PATH = Path(__file__).with_name("claude-dashboard-hook.py")
SPEC = importlib.util.spec_from_file_location("dashboard_hook", PATH)
HOOK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOOK)


class HookNormalizerTests(unittest.TestCase):
    def test_bash_never_sends_command(self):
        out = HOOK.normalize({
            "hook_event_name": "PreToolUse", "session_id": "secret-session",
            "cwd": "/work/demo", "tool_name": "Bash",
            "tool_input": {"command": "curl -H token=SECRET", "description": "Run tests"},
            "tool_response": {"stdout": "SECRET"},
        })
        encoded = str(out)
        self.assertEqual("Run tests", out["target"])
        self.assertNotIn("SECRET", encoded)
        self.assertNotIn("secret-session", encoded)

    def test_file_path_is_relative_and_prompt_is_dropped(self):
        out = HOOK.normalize({
            "hook_event_name": "PreToolUse", "session_id": "s",
            "cwd": "/work/demo", "tool_name": "Edit",
            "tool_input": {"file_path": "/work/demo/src/main.cpp", "content": "private"},
            "prompt": "private prompt",
        })
        self.assertEqual("src/main.cpp", out["target"])
        self.assertNotIn("prompt", out)
        self.assertNotIn("content", out)

    def test_web_target_only_contains_hostname(self):
        out = HOOK.normalize({
            "hook_event_name": "PreToolUse", "session_id": "s", "cwd": "/work/demo",
            "tool_name": "WebFetch", "tool_input": {"url": "https://example.com/private?q=secret"},
        })
        self.assertEqual("example.com", out["target"])

    def test_stop_failure_is_bounded(self):
        out = HOOK.normalize({
            "hook_event_name": "StopFailure", "session_id": "s", "cwd": "/work/demo",
            "error": "rate_limit", "last_assistant_message": "private",
        })
        self.assertEqual("Rate Limit", out["error"])
        self.assertNotIn("last_assistant_message", out)

    def test_model_switch_sends_only_sanitized_metrics(self):
        out = HOOK.normalize({
            "hook_event_name": "PostModelSwitch", "session_id": "secret-session",
            "cwd": "/work/demo", "to_model": "claude-opus-4-6-20261101",
            "context_tokens": 42840, "transcript_path": "/private/transcript.jsonl",
            "estimated_cache_write_usd": 9.99,
        })
        self.assertEqual("metrics", out["event"])
        self.assertEqual("Opus 4.6", out["model"])
        self.assertEqual(42840, out["contextTokens"])
        encoded = str(out)
        self.assertNotIn("secret-session", encoded)
        self.assertNotIn("transcript", encoded)
        self.assertNotIn("9.99", encoded)


class TranscriptMetricsTests(unittest.TestCase):
    def _transcript(self, entries, prefix=b""):
        tmp = tempfile.NamedTemporaryFile("wb", suffix=".jsonl", delete=False)
        self.addCleanup(os.unlink, tmp.name)
        tmp.write(prefix)
        for entry in entries:
            tmp.write(json.dumps(entry).encode() + b"\n")
        tmp.close()
        return tmp.name

    @staticmethod
    def _assistant(model, sidechain=False, **usage):
        return {"type": "assistant", "isSidechain": sidechain,
                "message": {"model": model, "usage": usage,
                            "content": [{"type": "text", "text": "PRIVATE"}]}}

    def _raw(self, path, event="PostToolUse"):
        return {"hook_event_name": event, "session_id": "secret-session",
                "cwd": "/work/demo", "tool_name": "Read", "transcript_path": path}

    def test_tool_event_adds_metrics_from_last_main_chain_turn(self):
        path = self._transcript([
            self._assistant("claude-sonnet-4-5", input_tokens=1, output_tokens=1),
            self._assistant("claude-opus-5-5", input_tokens=2,
                            cache_creation_input_tokens=700,
                            cache_read_input_tokens=116000, output_tokens=300),
            self._assistant("claude-haiku-4-5", sidechain=True, input_tokens=9),
            {"type": "user", "message": {"content": "PRIVATE prompt"}},
        ])
        payloads = HOOK.build_payloads(self._raw(path))
        self.assertEqual(["tool_end", "metrics"], [p["event"] for p in payloads])
        metrics = payloads[1]
        self.assertEqual("Opus 5.5", metrics["model"])
        self.assertEqual(117002, metrics["contextTokens"])
        self.assertEqual(payloads[0]["sessionId"], metrics["sessionId"])
        encoded = str(payloads)
        self.assertNotIn("PRIVATE", encoded)
        self.assertNotIn("secret-session", encoded)
        self.assertNotIn(path, encoded)

    def test_skips_synthetic_and_truncated_lines(self):
        path = self._transcript([
            self._assistant("claude-opus-5-5", input_tokens=10, output_tokens=5),
            self._assistant("<synthetic>", input_tokens=0, output_tokens=0),
        ], prefix=b'{"type": "assistant", "broken\n')
        payloads = HOOK.build_payloads(self._raw(path))
        self.assertEqual(15, payloads[1]["contextTokens"])

    def test_reads_only_tail_of_large_transcript(self):
        filler = {"type": "user", "message": {"content": "x" * 1000}}
        path = self._transcript([self._assistant("claude-opus-5-5", input_tokens=1)]
                                + [filler] * 400
                                + [self._assistant("claude-opus-5-5", input_tokens=42)])
        payloads = HOOK.build_payloads(self._raw(path))
        self.assertEqual(42, payloads[1]["contextTokens"])

    def test_missing_transcript_or_other_events_send_only_primary(self):
        self.assertEqual(1, len(HOOK.build_payloads(self._raw("/nonexistent/t.jsonl"))))
        path = self._transcript([self._assistant("claude-opus-5-5", input_tokens=1)])
        self.assertEqual(1, len(HOOK.build_payloads(self._raw(path, "SessionEnd"))))
        self.assertEqual(1, len(HOOK.build_payloads(self._raw(path, "TaskCreated"))))


if __name__ == "__main__":
    unittest.main()
