#!/usr/bin/env python3
"""Fan out Claude Code status-line metrics while preserving its existing output."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path


MAX_METRIC = 2_000_000
SEND_TIMEOUT = 1.5
SEND_GRACE = 0.25


def _clean(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(value.replace("\t", " ").replace("\r", " ").split())[:limit]


def _number(value, maximum):
    if isinstance(value, bool):
        return None
    try:
        return max(0, min(maximum, round(float(value))))
    except (TypeError, ValueError, OverflowError):
        return None


def _model_name(model):
    if not isinstance(model, dict):
        return ""
    value = _clean(model.get("display_name") or model.get("id"), 64)
    value = re.sub(r"^claude[ -]+", "", value, flags=re.IGNORECASE)
    match = re.match(r"^(opus|sonnet|haiku)[- ](\d+)(?:[-.](\d+))?", value, re.IGNORECASE)
    if match:
        version = match.group(2) + (f".{match.group(3)}" if match.group(3) else "")
        return f"{match.group(1).title()} {version}"[:32]
    return value[:32]


def _rate_limits(raw, observed_at):
    if not isinstance(raw, dict):
        return {}
    limits = {}
    for source, target in (("five_hour", "fiveHour"), ("seven_day", "sevenDay")):
        block = raw.get(source)
        if not isinstance(block, dict):
            continue
        used = block.get("used_percentage")
        if type(used) not in (int, float) or not 0 <= used <= 100:
            continue
        window = {"usedPercentage": used}
        reset = block.get("resets_at")
        try:
            if isinstance(reset, str):
                try:
                    reset = float(reset)
                except ValueError:
                    stamp = datetime.fromisoformat(reset.replace("Z", "+00:00"))
                    reset = stamp.timestamp() if stamp.tzinfo else None
            if type(reset) in (int, float) and 0 < reset < 253402300800:
                window["resetsAt"] = reset
        except (ValueError, OverflowError, OSError):
            pass
        limits[target] = window
    if limits:
        limits["observedAt"] = observed_at
    return limits


def normalize(raw, observed_at=None):
    if not isinstance(raw, dict):
        return None
    session = raw.get("session_id")
    if not isinstance(session, str) or not session:
        return None
    context = raw.get("context_window")
    context = context if isinstance(context, dict) else {}
    input_tokens = _number(context.get("total_input_tokens"), MAX_METRIC)
    output_tokens = _number(context.get("total_output_tokens"), MAX_METRIC)
    window = _number(context.get("context_window_size"), MAX_METRIC)
    pct = _number(context.get("used_percentage"), 100)
    model = _model_name(raw.get("model"))

    payload = {
        "v": 1,
        "event": "metrics",
        "sessionId": hashlib.sha256(session.encode("utf-8", "replace")).hexdigest()[:16],
    }
    cwd = raw.get("workspace", {}).get("current_dir") if isinstance(raw.get("workspace"), dict) else ""
    cwd = cwd or raw.get("cwd")
    if isinstance(cwd, str) and cwd:
        payload["project"] = _clean(Path(cwd).name, 40)
    if model:
        payload["model"] = model
    if input_tokens is not None or output_tokens is not None:
        payload["contextTokens"] = min(MAX_METRIC, (input_tokens or 0) + (output_tokens or 0))
    if window is not None:
        payload["contextWindow"] = window
    if pct is not None:
        payload["contextPct"] = pct
    limits = _rate_limits(raw.get("rate_limits"), time.time() if observed_at is None else observed_at)
    if limits:
        payload["rateLimits"] = limits
    if not any(key in payload for key in
               ("model", "contextTokens", "contextWindow", "contextPct", "rateLimits")):
        return None
    return payload


def _send(payload):
    base = os.environ.get("CLAUDE_DASH_URL", "").rstrip("/")
    if not payload or not base:
        return
    if base.endswith("/usage"):
        base = base[:-6]
    body = json.dumps(payload, separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("CLAUDE_DASH_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"{base}/state", data=body, method="POST", headers=headers)
    try:
        urllib.request.urlopen(request, timeout=SEND_TIMEOUT).close()
    except Exception as error:
        if os.environ.get("CLAUDE_DASH_DEBUG") == "1":
            detail = (f"HTTP {error.code}"
                      if isinstance(error, urllib.error.HTTPError)
                      else type(error).__name__)
            sys.stderr.write(f"dashboard metrics send failed: {detail}\n")


def _wait_for_sender(sender):
    sender.join(SEND_TIMEOUT + SEND_GRACE)
    if sender.is_alive() and os.environ.get("CLAUDE_DASH_DEBUG") == "1":
        sys.stderr.write("dashboard metrics send exceeded deadline\n")


def main():
    passthrough = sys.argv[2:] if len(sys.argv) > 1 and sys.argv[1] == "--" else []
    raw_bytes = sys.stdin.buffer.read()
    observed_at = time.time()
    try:
        payload = normalize(json.loads(raw_bytes), observed_at)
    except Exception:
        payload = None

    # Keep the request concurrent with the existing status-line command. The
    # grace period lets urlopen report its timeout, while the daemon flag keeps
    # an unexpectedly stuck resolver from blocking Claude Code indefinitely.
    sender = threading.Thread(target=_send, args=(payload,), daemon=True)
    sender.start()

    if not passthrough:
        _wait_for_sender(sender)
        return 0
    try:
        result = subprocess.run(passthrough, input=raw_bytes, capture_output=True, check=False)
    except OSError as error:
        sys.stderr.write(f"dashboard status-line passthrough failed: {error}\n")
        _wait_for_sender(sender)
        return 127
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    _wait_for_sender(sender)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
