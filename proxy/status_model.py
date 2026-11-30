"""Thread-safe, transport-independent Claude Code dashboard state."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


ACTIVE_STATES = {"thinking", "working"}
TERMINAL_STATES = {"done", "error"}
EVENTS = {
    "session_start", "prompt", "tool_start", "tool_end",
    "task_created", "task_completed", "done", "error", "session_end", "metrics",
}
LEGACY_EVENTS = {"start": "prompt", "beat": "tool_start", "stop": "done"}


def _text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.replace("\t", " ").replace("\r", " ").split())[:limit]


@dataclass
class Session:
    session_id: str
    state: str = "idle"
    project: str = ""
    tool: str = ""
    target: str = ""
    message: str = ""
    started_at: float = 0.0
    updated_at: float = 0.0
    revision: int = 0
    tasks: dict[str, bool] = field(default_factory=dict)
    model: str = ""
    context_tokens: int = 0
    context_window: int = 0
    context_pct: int = 0
    metrics_at: float = 0.0


class StatusStore:
    def __init__(self, activity_ttl: int = 600, terminal_ttl: int = 60,
                 metrics_ttl: int = 3600):
        self.activity_ttl = activity_ttl
        self.terminal_ttl = terminal_ttl
        self.metrics_ttl = metrics_ttl
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}
        self._revision = 0
        self._visible_revision = 0
        self._visible_signature = None
        self._seen = False

    def reset(self) -> None:
        with self._lock:
            self._sessions.clear()
            self._revision = 0
            self._visible_revision = 0
            self._visible_signature = None
            self._seen = False

    def record(self, payload: dict, legacy_event: str = "", now: float | None = None) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
        event = LEGACY_EVENTS.get(legacy_event, payload.get("event", ""))
        if event not in EVENTS:
            raise ValueError("unsupported event")
        sid = _text(payload.get("sessionId") or payload.get("session_id") or "default", 64)
        if not sid:
            sid = "default"
        now = time.time() if now is None else now

        with self._lock:
            self._seen = True
            self._prune(now)
            if event != "metrics":
                self._revision += 1
            if event == "session_end":
                self._sessions.pop(sid, None)
                return self._snapshot(now)

            session = self._sessions.get(sid)
            if session is None:
                if len(self._sessions) >= 256:
                    oldest = min(self._sessions, key=lambda k: self._sessions[k].updated_at)
                    del self._sessions[oldest]
                session = Session(sid, started_at=now)
                self._sessions[sid] = session

            project = _text(payload.get("project"), 40)
            if project:
                session.project = project

            if event == "metrics":
                model = _text(payload.get("model"), 32)
                if model:
                    session.model = model
                if "contextTokens" in payload:
                    session.context_tokens = self._metric(payload["contextTokens"], 2_000_000)
                    session.metrics_at = now if session.context_tokens > 0 else 0.0
                if "contextWindow" in payload:
                    session.context_window = self._metric(payload["contextWindow"], 2_000_000)
                if "contextPct" in payload:
                    session.context_pct = self._metric(payload["contextPct"], 100)
                elif session.context_window:
                    session.context_pct = min(
                        100, round(100 * session.context_tokens / session.context_window))
                return self._snapshot(now)

            session.updated_at = now
            session.revision = self._revision

            if event == "session_start":
                session.state = "idle"
                session.started_at = now
            elif event == "prompt":
                session.state = "thinking"
                session.started_at = now
                session.tool = ""
                session.target = ""
                session.message = ""
            elif event == "tool_start":
                session.state = "working"
                session.tool = _text(payload.get("tool"), 24) or "Tool"
                session.target = _text(payload.get("target"), 72)
            elif event == "tool_end":
                session.state = "thinking"
            elif event == "task_created":
                task_id = _text(payload.get("taskId"), 48)
                if task_id:
                    session.tasks.setdefault(task_id, False)
            elif event == "task_completed":
                task_id = _text(payload.get("taskId"), 48)
                if task_id:
                    session.tasks[task_id] = True
            elif event == "done":
                session.state = "done"
                session.tool = ""
                session.target = ""
            elif event == "error":
                session.state = "error"
                session.message = _text(payload.get("error"), 120) or "Claude Code stopped"

            return self._snapshot(now)

    @staticmethod
    def _metric(value, maximum: int) -> int:
        if isinstance(value, bool):
            return 0
        try:
            return max(0, min(maximum, int(round(float(value)))))
        except (TypeError, ValueError, OverflowError):
            return 0

    def snapshot(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            self._prune(now)
            return self._snapshot(now)

    def activity(self, now: float | None = None) -> str:
        snap = self.snapshot(now)
        if not self._seen:
            return "unknown"
        return "running" if snap["activeCount"] else "idle"

    def _prune(self, now: float) -> None:
        expired = []
        for sid, session in self._sessions.items():
            age = now - session.updated_at
            if session.state in ACTIVE_STATES and age > self.activity_ttl:
                expired.append(sid)
            elif session.state in TERMINAL_STATES and age > self.terminal_ttl:
                expired.append(sid)
            if session.metrics_at and now - session.metrics_at > self.metrics_ttl:
                session.model = ""
                session.context_tokens = 0
                session.context_window = 0
                session.context_pct = 0
                session.metrics_at = 0.0
        for sid in expired:
            del self._sessions[sid]

    def _snapshot(self, now: float) -> dict:
        active = [s for s in self._sessions.values() if s.state in ACTIVE_STATES]
        candidates = active or [s for s in self._sessions.values() if s.state in TERMINAL_STATES]
        selected = max(candidates, key=lambda s: s.updated_at) if candidates else None
        signature = (None, len(active)) if selected is None else (
            selected.session_id, selected.revision, len(active))
        if signature != self._visible_signature:
            self._visible_signature = signature
            self._visible_revision += 1
        if selected is None:
            return {
                "v": 1, "revision": self._visible_revision, "state": "idle",
                "project": "", "tool": "", "target": "", "message": "",
                "elapsedSec": 0, "tasks": {"done": 0, "total": 0},
                "activeCount": len(active), "updatedAgoSec": 0,
                "model": "", "contextTokens": 0, "contextWindow": 0,
                "contextPct": 0, "metricsAvailable": False, "metricsAgeSec": 0,
            }
        return {
            "v": 1,
            "revision": self._visible_revision,
            "state": selected.state,
            "project": selected.project,
            "tool": selected.tool,
            "target": selected.target,
            "message": selected.message,
            "elapsedSec": max(0, int(now - selected.started_at)),
            "tasks": {
                "done": sum(1 for complete in selected.tasks.values() if complete),
                "total": len(selected.tasks),
            },
            "activeCount": len(active),
            "updatedAgoSec": max(0, int(now - selected.updated_at)),
            "model": selected.model,
            "contextTokens": selected.context_tokens,
            "contextWindow": selected.context_window,
            "contextPct": selected.context_pct,
            "metricsAvailable": bool(selected.metrics_at),
            "metricsAgeSec": max(0, int(now - selected.metrics_at))
                if selected.metrics_at else 0,
        }
