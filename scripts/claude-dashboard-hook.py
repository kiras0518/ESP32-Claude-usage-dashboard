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


# Events after which the transcript holds a fresh assistant turn worth reporting.
# The statusLine wrapper normally supplies metrics, but hosts that never run a
# statusLine command (e.g. the Claude desktop app) only deliver hook events.
TRANSCRIPT_METRIC_EVENTS = {"prompt", "tool_start", "tool_end", "done"}
TRANSCRIPT_TAIL_BYTES = 256 * 1024
MAX_METRIC = 2_000_000


def _last_usage(path):
    """Return (model, usage) of the newest main-chain assistant turn, or None."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - TRANSCRIPT_TAIL_BYTES))
        lines = fh.read().splitlines()
    if size > TRANSCRIPT_TAIL_BYTES:
        lines = lines[1:]   # first line is likely cut mid-record
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        if entry.get("isSidechain"):
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        usage = message.get("usage")
        model = message.get("model")
        if isinstance(usage, dict) and isinstance(model, str) and not model.startswith("<"):
            return model, usage
    return None


def transcript_metrics(raw, event):
    """Build a sanitized metrics event from the transcript's last usage block."""
    if event not in TRANSCRIPT_METRIC_EVENTS or not isinstance(raw, dict):
        return None
    path = raw.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None
    try:
        found = _last_usage(Path(path).expanduser())
    except OSError:
        return None
    if not found:
        return None
    model, usage = found
    total = 0
    for key in ("input_tokens", "cache_creation_input_tokens",
                "cache_read_input_tokens", "output_tokens"):
        value = _metric(usage.get(key), MAX_METRIC)
        total += value or 0
    out = {"event": "metrics"}
    name = _model_name(model)
    if name:
        out["model"] = name
    if total:
        out["contextTokens"] = min(MAX_METRIC, total)
    return out if len(out) > 1 else None


def build_payloads(raw):
    payload = normalize(raw)
    if not payload:
        return []
    payloads = [payload]
    metrics = transcript_metrics(raw, payload["event"])
    if metrics:
        payloads.append({
            "v": 1, "sessionId": payload["sessionId"],
            "project": payload["project"], **metrics,
        })
    return payloads


def _post(base, payload):
    body = json.dumps(payload, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("CLAUDE_DASH_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{base}/state", data=body, method="POST", headers=headers)
    urllib.request.urlopen(request, timeout=2).close()


def main():
    try:
        raw = json.load(sys.stdin)
        base = os.environ.get("CLAUDE_DASH_URL", "").rstrip("/")
        if base.endswith("/usage"):
            base = base[:-6]
        if not base:
            return 0
        for payload in build_payloads(raw):
            _post(base, payload)
    except Exception:  # A dashboard must never delay or break Claude Code.
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
