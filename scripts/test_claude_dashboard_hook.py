import importlib.util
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


if __name__ == "__main__":
    unittest.main()
