"""Usage observation merging and secure last-good snapshot persistence.

This module is deliberately independent of HTTP and OAuth.  Both upstream
OAuth reads and Claude Code status-line events enter through the same merger,
which makes freshness and reset handling deterministic and easy to test.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path


SCHEMA_VERSION = 1
MAX_SNAPSHOT_BYTES = 64 * 1024
WINDOWS = ("fiveHour", "sevenDay", "sevenDayOpus")
SOURCES = ("oauth", "statusline")
SOURCE_PRIORITY = {"oauth": 0, "statusline": 1}


def epoch_from_any(value):
    """Return an epoch timestamp for an ISO string or epoch seconds/millis."""
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        value = float(value)
        if value > 1e12:
            value /= 1000.0
        return value if 0 < value < 253402300800 else None
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return stamp.timestamp() if stamp.tzinfo else None
        except (ValueError, OverflowError, OSError):
            return None
    return None


def iso_from_epoch(value):
    if value is None:
        return ""
    try:
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        return ""


class UsageMerger:
    """Thread-safe, per-window last-observation merger."""

    def __init__(self):
        self._lock = threading.RLock()
        self._windows = {}

    def clear(self):
        with self._lock:
            self._windows.clear()

    def accept(self, window, utilization, resets_at, observed_at, source, now=None):
        now = time.time() if now is None else now
        if window not in WINDOWS or source not in SOURCES:
            return False
        if isinstance(observed_at, bool) or not isinstance(observed_at, (int, float)):
            return False
        observed_at = float(observed_at)
        if observed_at <= 0 or observed_at > now + 60:
            return False
        if isinstance(utilization, bool) or not isinstance(utilization, (int, float)):
            return False
        if not 0 <= utilization <= 100:
            return False
        reset_epoch = epoch_from_any(resets_at)
        if resets_at not in (None, "") and reset_epoch is None:
            return False
        if reset_epoch is not None and reset_epoch <= observed_at:
            return False

        candidate = {
            "utilization": max(0, min(100, round(float(utilization)))),
            "resetsAt": reset_epoch,
            "observedAt": observed_at,
            "source": source,
        }
        with self._lock:
            previous = self._windows.get(window)
            if previous:
                old_key = (previous["observedAt"], SOURCE_PRIORITY[previous["source"]])
                new_key = (candidate["observedAt"], SOURCE_PRIORITY[source])
                if new_key <= old_key:
                    return False
            self._windows[window] = candidate
        return True

    def accept_body(self, body, observed_at, source, now=None):
        changed = False
        for window in WINDOWS:
            block = body.get(window) if isinstance(body, dict) else None
            if not isinstance(block, dict) or not block.get("available"):
                continue
            changed |= self.accept(
                window, block.get("utilization"), block.get("resetsAt"),
                observed_at, source, now=now,
            )
        return changed

    def has_observations(self):
        with self._lock:
            return bool(self._windows)

    def newest_observed_at(self):
        with self._lock:
            return max((item["observedAt"] for item in self._windows.values()), default=0.0)

    def response(self, now=None, stale_seconds=120):
        now = time.time() if now is None else now
        with self._lock:
            observations = {key: dict(value) for key, value in self._windows.items()}

        body = {"valid": True, "model": ""}
        active = []
        for window in WINDOWS:
            item = observations.get(window)
            if not item or (item["resetsAt"] is not None and now >= item["resetsAt"]):
                body[window] = {"available": False, "utilization": 0, "resetsAt": ""}
                continue
            age = max(0, int(now - item["observedAt"]))
            stale = age > stale_seconds
            body[window] = {
                "available": True,
                "utilization": item["utilization"],
                "resetsAt": iso_from_epoch(item["resetsAt"]),
                "source": item["source"],
                "observedAt": item["observedAt"],
                "dataAgeSec": age,
                "stale": stale,
            }
            active.append(item)
        newest = max((item["observedAt"] for item in active), default=0.0)
        body["fetchedAt"] = iso_from_epoch(newest)
        body["stale"] = any(body[key].get("stale", False) for key in WINDOWS)
        return body

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        with self._lock:
            windows = {
                key: {
                    "utilization": item["utilization"],
                    "resetsAt": iso_from_epoch(item["resetsAt"]),
                    "observedAt": item["observedAt"],
                    "source": item["source"],
                }
                for key, item in self._windows.items()
            }
        return {"schemaVersion": SCHEMA_VERSION, "savedAt": now, "windows": windows}

    def restore(self, document, now=None):
        now = time.time() if now is None else now
        if not isinstance(document, dict) or document.get("schemaVersion") != SCHEMA_VERSION:
            raise ValueError("unsupported snapshot schema")
        saved_at = document.get("savedAt")
        if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
            raise ValueError("invalid snapshot timestamp")
        if saved_at <= 0 or saved_at > now + 60:
            raise ValueError("snapshot timestamp is in the future")
        windows = document.get("windows")
        if not isinstance(windows, dict):
            raise ValueError("invalid snapshot windows")

        restored = UsageMerger()
        for window, item in windows.items():
            if window not in WINDOWS or not isinstance(item, dict):
                raise ValueError("invalid snapshot window")
            reset = epoch_from_any(item.get("resetsAt"))
            if reset is not None and reset <= now:
                continue
            if not restored.accept(
                window, item.get("utilization"), item.get("resetsAt"),
                item.get("observedAt"), item.get("source"), now=now,
            ):
                raise ValueError("invalid snapshot observation")

        with self._lock, restored._lock:
            self._windows = {key: dict(value) for key, value in restored._windows.items()}
        return bool(self._windows)


class SnapshotStore:
    """Read and atomically replace a private snapshot file."""

    def __init__(self, path):
        self.path = Path(path).expanduser()

    @staticmethod
    def _owned_private_regular(path):
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) and not path.is_symlink()
                and info.st_uid == os.getuid() and info.st_size <= MAX_SNAPSHOT_BYTES
                and info.st_mode & 0o777 == 0o600)

    def _validate_parent(self):
        parent = self.path.parent
        info = parent.lstat()
        if (parent.is_symlink() or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.getuid() or info.st_mode & 0o777 != 0o700):
            raise ValueError("unsafe snapshot directory")
        return parent

    def load(self):
        if not self.path.exists() and not self.path.is_symlink():
            return None
        self._validate_parent()
        if not self._owned_private_regular(self.path):
            raise ValueError("unsafe snapshot file")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.path, flags)
        try:
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o777 != 0o600
                    or info.st_size > MAX_SNAPSHOT_BYTES):
                raise ValueError("unsafe snapshot file")
            with os.fdopen(descriptor, "rb") as source:
                raw = source.read(MAX_SNAPSHOT_BYTES + 1)
                descriptor = None
        finally:
            if descriptor is not None:
                os.close(descriptor)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            raise ValueError("snapshot is too large")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("invalid snapshot JSON") from error

    def save(self, document):
        payload = json.dumps(document, separators=(",", ":"), sort_keys=True).encode("utf-8")
        if len(payload) > MAX_SNAPSHOT_BYTES:
            raise ValueError("snapshot is too large")
        parent = self.path.parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(parent, 0o700)
        self._validate_parent()
        if self.path.exists() or self.path.is_symlink():
            if not self._owned_private_regular(self.path):
                raise ValueError("unsafe snapshot file")

        descriptor, temp_name = tempfile.mkstemp(prefix=".usage-snapshot-", dir=parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp_name, self.path)
            directory_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass


class SnapshotWriter:
    """Coalesce bursts of observations into at most one write per delay."""

    def __init__(self, merger, store, delay=0.25, on_error=None):
        self.merger = merger
        self.store = store
        self.delay = delay
        self.on_error = on_error
        self._lock = threading.Lock()
        self._timer = None
        self._dirty = False

    def schedule(self):
        with self._lock:
            self._dirty = True
            if self._timer is not None:
                return
            self._timer = threading.Timer(self.delay, self._write)
            self._timer.daemon = True
            self._timer.start()

    def _write(self):
        with self._lock:
            self._dirty = False
        try:
            self.store.save(self.merger.snapshot())
        except Exception as error:  # persistence never takes the proxy down
            if self.on_error:
                self.on_error(error)
        finally:
            with self._lock:
                if self._dirty:
                    self._timer = threading.Timer(self.delay, self._write)
                    self._timer.daemon = True
                    self._timer.start()
                else:
                    self._timer = None

    def flush(self):
        with self._lock:
            timer = self._timer
            self._timer = None
            self._dirty = False
            if timer is not None:
                timer.cancel()
        self.store.save(self.merger.snapshot())


class HeaderProbe:
    """Disabled boundary for a possible inference-header implementation."""

    enabled = False

    def observe(self):
        return None
