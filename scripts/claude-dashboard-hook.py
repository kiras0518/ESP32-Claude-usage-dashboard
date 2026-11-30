#!/usr/bin/env python3
"""Send a minimal, non-blocking Claude Code status event to the dashboard."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


EVENT_MAP = {
    "SessionStart": "session_start",
    "UserPromptSubmit": "prompt",
    "PreToolUse": "tool_start",
    "PostToolUse": "tool_end",
    "PostToolUseFailure": "tool_end",
    "TaskCreated": "task_created",
    "TaskCompleted": "task_completed",
    "Stop": "done",
    "StopFailure": "error",
    "PostModelSwitch": "metrics",
    "SessionEnd": "session_end",
}


def _clean(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(value.replace("\t", " ").replace("\r", " ").split())[:limit]


def _model_name(value):
    value = _clean(value, 64)
    if not value:
        return ""
    value = re.sub(r"^claude[ -]+", "", value, flags=re.IGNORECASE)
    match = re.match(r"^(opus|sonnet|haiku)[- ](\d+)(?:[-.](\d+))?", value, re.IGNORECASE)
    if match:
        version = match.group(2) + (f".{match.group(3)}" if match.group(3) else "")
        return f"{match.group(1).title()} {version}"[:32]
    return value[:32]


def _metric(value, maximum):
    if isinstance(value, bool):
        return None
    try:
        return max(0, min(maximum, round(float(value))))
    except (TypeError, ValueError, OverflowError):
        return None


def _relative_path(value, cwd):
    if not isinstance(value, str) or not value:
        return ""
    try:
        path = Path(value).expanduser().resolve()
        root = Path(cwd).expanduser().resolve()
        return _clean(str(path.relative_to(root)), 72)
    except (OSError, ValueError):
        return _clean(Path(value).name, 72)


def _target(tool, tool_input, cwd):
    if not isinstance(tool_input, dict):
        return ""
    if tool == "Bash":
        return _clean(tool_input.get("description"), 72) or "Shell command"
    for key in ("file_path", "path"):
        if tool_input.get(key):
            return _relative_path(tool_input[key], cwd)
    if tool in ("WebFetch", "WebSearch"):
        raw = tool_input.get("url", "")
        if raw:
            return _clean(urlsplit(raw).hostname or "Web", 72)
        return "Web search"
    return ""


def normalize(raw):
    if not isinstance(raw, dict):
        return None
    hook_name = raw.get("hook_event_name", "")
    event = EVENT_MAP.get(hook_name)
    if not event:
        return None
    session = str(raw.get("session_id") or "default").encode("utf-8", "replace")
    cwd = raw.get("cwd") if isinstance(raw.get("cwd"), str) else ""
    project = Path(cwd).name if cwd else "Claude Code"
    out = {
        "v": 1,
        "event": event,
        "sessionId": hashlib.sha256(session).hexdigest()[:16],
        "project": _clean(project, 40),
    }
    if event in ("tool_start", "tool_end"):
        tool = _clean(raw.get("tool_name"), 24)
        if tool:
            out["tool"] = tool
        target = _target(tool, raw.get("tool_input"), cwd)
        if target:
            out["target"] = target
    elif event in ("task_created", "task_completed"):
        task_id = _clean(raw.get("task_id"), 48)
        if task_id:
            out["taskId"] = task_id
        subject = _clean(raw.get("task_subject"), 72)
        if subject:
            out["taskSubject"] = subject
    elif event == "error":
        error = _clean(raw.get("error"), 48) or "unknown"
        out["error"] = f"{error.replace('_', ' ').title()}"
    elif event == "metrics":
        model = _model_name(raw.get("to_model"))
        tokens = _metric(raw.get("context_tokens"), 2_000_000)
        if model:
            out["model"] = model
        if tokens is not None:
            out["contextTokens"] = tokens
    return out


def main():
    try:
        raw = json.load(sys.stdin)
        payload = normalize(raw)
        base = os.environ.get("CLAUDE_DASH_URL", "").rstrip("/")
        if base.endswith("/usage"):
            base = base[:-6]
        if not payload or not base:
            return 0
        body = json.dumps(payload, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json"}
        token = os.environ.get("CLAUDE_DASH_TOKEN", "")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            f"{base}/state", data=body, method="POST", headers=headers)
        urllib.request.urlopen(request, timeout=2).close()
    except Exception:  # A dashboard must never delay or break Claude Code.
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
