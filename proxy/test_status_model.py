import unittest

from status_model import StatusStore


class StatusStoreTests(unittest.TestCase):
    def setUp(self):
        self.store = StatusStore(activity_ttl=10, terminal_ttl=5)

    def record(self, event, sid="a", now=100, **extra):
        body = {"event": event, "sessionId": sid, "project": "demo", **extra}
        return self.store.record(body, now=now)

    def test_event_flow_and_revision(self):
        thinking = self.record("prompt")
        working = self.record("tool_start", now=101, tool="Edit", target="src/main.cpp")
        done = self.record("done", now=103)
        self.assertEqual("thinking", thinking["state"])
        self.assertEqual(("working", "Edit", "src/main.cpp"),
                         (working["state"], working["tool"], working["target"]))
        self.assertEqual("done", done["state"])
        self.assertLess(thinking["revision"], working["revision"])
        self.assertLess(working["revision"], done["revision"])

    def test_latest_active_session_wins_and_count_is_reported(self):
        self.record("prompt", "older", 100)
        snap = self.record("tool_start", "newer", 101, tool="Bash")
        self.assertEqual("newer", max(self.store._sessions, key=lambda k: self.store._sessions[k].updated_at))
        self.assertEqual(2, snap["activeCount"])
        self.assertEqual("working", snap["state"])

    def test_terminal_never_hides_an_active_session(self):
        self.record("tool_start", "active", 100, tool="Read")
        snap = self.record("done", "finished", 101)
        self.assertEqual("working", snap["state"])
        self.assertEqual(1, snap["activeCount"])

    def test_tasks_and_ttl(self):
        self.record("prompt", now=100)
        self.record("task_created", now=101, taskId="1")
        snap = self.record("task_completed", now=102, taskId="1")
        self.assertEqual({"done": 1, "total": 1}, snap["tasks"])
        self.assertEqual("idle", self.store.snapshot(now=113)["state"])

    def test_legacy_events_remain_compatible(self):
        snap = self.store.record({"session_id": "old"}, legacy_event="start", now=100)
        self.assertEqual("thinking", snap["state"])
        snap = self.store.record({"session_id": "old"}, legacy_event="stop", now=101)
        self.assertEqual("done", snap["state"])

    def test_strings_are_bounded_and_flattened(self):
        snap = self.record("error", error="secret\n" + "x" * 200)
        self.assertNotIn("\n", snap["message"])
        self.assertLessEqual(len(snap["message"]), 120)

    def test_visible_revision_is_monotonic_when_selected_session_ends(self):
        older = self.record("prompt", "older", 100)
        newer = self.record("prompt", "newer", 101)
        after_end = self.record("session_end", "newer", 102)
        self.assertGreater(newer["revision"], older["revision"])
        self.assertGreater(after_end["revision"], newer["revision"])
        self.assertEqual("thinking", after_end["state"])

    def test_hidden_session_update_does_not_change_visible_revision(self):
        self.record("prompt", "hidden", 100)
        visible = self.record("tool_start", "visible", 101, tool="Read")
        hidden_update = self.record("tool_start", "hidden", 100.5, tool="Edit")
        self.assertEqual(visible["revision"], hidden_update["revision"])

    def test_metrics_attach_to_session_without_changing_state_or_revision(self):
        thinking = self.record("prompt", now=100)
        metrics = self.record(
            "metrics", now=101, model="Opus 4.6", contextTokens=42840,
            contextWindow=200000, contextPct=21)
        self.assertEqual("thinking", metrics["state"])
        self.assertEqual(thinking["revision"], metrics["revision"])
        self.assertEqual("Opus 4.6", metrics["model"])
        self.assertEqual(42840, metrics["contextTokens"])
        self.assertEqual(200000, metrics["contextWindow"])
        self.assertEqual(21, metrics["contextPct"])
        self.assertTrue(metrics["metricsAvailable"])

    def test_metrics_do_not_change_active_session_selection(self):
        self.record("prompt", "older", 100)
        visible = self.record("prompt", "visible", 101)
        metrics = self.record("metrics", "older", 102, model="Sonnet 4.6",
                              contextTokens=1000)
        self.assertEqual(visible["revision"], metrics["revision"])
        self.assertEqual("", metrics["model"])

    def test_metrics_are_clamped_and_expire(self):
        store = StatusStore(activity_ttl=100, terminal_ttl=5, metrics_ttl=10)
        store.record({"event": "prompt", "sessionId": "a"}, now=100)
        snap = store.record({
            "event": "metrics", "sessionId": "a", "model": "x" * 100,
            "contextTokens": 9_000_000, "contextWindow": -1,
            "contextPct": 250,
        }, now=101)
        self.assertEqual(32, len(snap["model"]))
        self.assertEqual(2_000_000, snap["contextTokens"])
        self.assertEqual(0, snap["contextWindow"])
        self.assertEqual(100, snap["contextPct"])
        expired = store.snapshot(now=112)
        self.assertFalse(expired["metricsAvailable"])
        self.assertEqual("", expired["model"])

    def test_model_without_token_snapshot_keeps_tokens_unavailable(self):
        self.record("prompt", now=100)
        snap = self.record("metrics", now=101, model="Opus 4.6",
                           contextTokens=0, contextWindow=200000)
        self.assertEqual("Opus 4.6", snap["model"])
        self.assertFalse(snap["metricsAvailable"])
        self.assertEqual(0, snap["contextTokens"])


if __name__ == "__main__":
    unittest.main()
