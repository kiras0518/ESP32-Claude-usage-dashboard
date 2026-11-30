import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from usage_sync import SnapshotStore, SnapshotWriter, UsageMerger


class UsageMergerTests(unittest.TestCase):
    def test_latest_observation_wins_and_statusline_wins_tie(self):
        merger = UsageMerger()
        now = 1_800_000_000
        self.assertTrue(merger.accept("fiveHour", 10, now + 3600, now - 10, "oauth", now))
        self.assertFalse(merger.accept("fiveHour", 20, now + 3600, now - 20, "statusline", now))
        self.assertTrue(merger.accept("fiveHour", 0, now + 3600, now - 10, "statusline", now))
        result = merger.response(now, stale_seconds=120)["fiveHour"]
        self.assertEqual(0, result["utilization"])
        self.assertEqual("statusline", result["source"])
        self.assertEqual(10, result["dataAgeSec"])
        self.assertFalse(result["stale"])

    def test_future_observation_is_rejected_and_reset_window_expires(self):
        merger = UsageMerger()
        now = 1_800_000_000
        self.assertFalse(merger.accept("fiveHour", 10, None, now + 61, "oauth", now))
        self.assertTrue(merger.accept("sevenDay", 44, now + 5, now - 1, "oauth", now))
        self.assertFalse(merger.response(now + 5)["sevenDay"]["available"])


class SnapshotStoreTests(unittest.TestCase):
    def test_round_trip_restores_last_good(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state" / "usage.json"
            source = UsageMerger()
            source.accept("fiveHour", 64, now + 3600, now - 30, "oauth", now)
            store = SnapshotStore(path)
            store.save(source.snapshot(now))

            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            self.assertEqual(0o700, path.parent.stat().st_mode & 0o777)
            restored = UsageMerger()
            self.assertTrue(restored.restore(store.load(), now=now))
            self.assertEqual(64, restored.response(now)["fiveHour"]["utilization"])

    def test_rejects_symlink_insecure_permissions_oversize_and_bad_json(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.write_text("{}")
            os.chmod(target, 0o600)
            link = root / "link"
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                SnapshotStore(link).load()

            insecure = root / "insecure"
            insecure.write_text("{}")
            os.chmod(insecure, 0o644)
            with self.assertRaises(ValueError):
                SnapshotStore(insecure).load()

            oversized = root / "oversized"
            oversized.write_bytes(b"x" * (64 * 1024 + 1))
            os.chmod(oversized, 0o600)
            with self.assertRaises(ValueError):
                SnapshotStore(oversized).load()

            invalid = root / "invalid"
            invalid.write_text("not-json")
            os.chmod(invalid, 0o600)
            with self.assertRaises(ValueError):
                SnapshotStore(invalid).load()

            wrong_mode = root / "wrong-mode"
            wrong_mode.write_text("{}")
            os.chmod(wrong_mode, 0o400)
            with self.assertRaises(ValueError):
                SnapshotStore(wrong_mode).load()

    def test_invalid_snapshot_does_not_replace_existing_state(self):
        now = time.time()
        merger = UsageMerger()
        merger.accept("fiveHour", 25, now + 3600, now - 1, "oauth", now)
        with self.assertRaises(ValueError):
            merger.restore({"schemaVersion": 99, "savedAt": now, "windows": {}}, now)
        self.assertEqual(25, merger.response(now)["fiveHour"]["utilization"])

    def test_update_arriving_during_write_is_not_dropped(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingStore:
            def __init__(self):
                self.documents = []

            def save(self, document):
                self.documents.append(document)
                if len(self.documents) == 1:
                    entered.set()
                    release.wait(1)

        merger = UsageMerger()
        now = time.time()
        merger.accept("fiveHour", 10, None, now, "oauth", now)
        store = BlockingStore()
        writer = SnapshotWriter(merger, store, delay=0.01)
        writer.schedule()
        self.assertTrue(entered.wait(1))
        merger.accept("fiveHour", 20, None, now + 0.01, "oauth", now + 0.01)
        writer.schedule()
        release.set()
        deadline = time.time() + 1
        while len(store.documents) < 2 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(2, len(store.documents))
        self.assertEqual(20, store.documents[-1]["windows"]["fiveHour"]["utilization"])


if __name__ == "__main__":
    unittest.main()
