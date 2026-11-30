#!/usr/bin/env bash
#
# claude-state-hook.sh — legacy compatibility hook for the usage proxy.
# The recommended integration is the Python hook and status-line wrapper in
# docs/claude-code-hooks.md; keep this script only for older installations.
#
# Wire it to Claude Code hooks only when maintaining an older installation:
#   UserPromptSubmit → claude-state-hook.sh start
#   PostToolUse      → claude-state-hook.sh beat    (keeps long runs alive)
#   Stop, SessionEnd → claude-state-hook.sh stop
#
# Claude Code passes the hook payload (incl. session_id) on stdin; it is
# forwarded as-is so parallel sessions are tracked separately.
#
# Config (environment of the Claude Code process):
#   CLAUDE_DASH_URL    proxy base URL, e.g. http://192.168.1.10:8787
#   CLAUDE_DASH_TOKEN  the proxy's AUTH_TOKEN (omit if the proxy has none)
#
# A hook must never slow down or break Claude: short timeout, always exit 0.

event="${1:-}"
case "$event" in start|beat|stop) ;; *) exit 0 ;; esac
[ -n "${CLAUDE_DASH_URL:-}" ] || exit 0

auth=()
[ -n "${CLAUDE_DASH_TOKEN:-}" ] && auth=(-H "Authorization: Bearer ${CLAUDE_DASH_TOKEN}")

# stdin may be a terminal when run by hand — don't wait on it then.
if [ -t 0 ]; then body=""; else body="$(cat)"; fi

curl -s -m 2 -o /dev/null -X POST "${auth[@]}" \
  -H "Content-Type: application/json" \
  --data-binary "${body:-{\}}" \
  "${CLAUDE_DASH_URL%/}/state?event=${event}" || true
exit 0
