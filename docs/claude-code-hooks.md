# Claude Code hooks and live status

Usage percentages and live Claude Code status are separate paths:

```text
Anthropic /api/oauth/usage ──> Proxy /usage ──> ESP32 usage screen
Claude Code hooks ───────────> Proxy /state ──> ESP32 state screen
Claude Code status line ─────> Proxy /state ──> model/context metrics
Claude Code hooks (fallback) ─> Proxy /state ──> model/context metrics
```

This distinction is important: a working `/usage` endpoint does not prove that
Thinking, Model, or Tokens data is being sent.

## Environment

Set these variables in the environment that starts Claude Code:

```bash
export CLAUDE_DASH_URL=http://<proxy-host>:8787
export CLAUDE_DASH_TOKEN=<same-value-as-proxy-AUTH_TOKEN>
```

Use the Proxy base URL, not the ESP32 `/usage` URL. The scripts remove a trailing
`/usage` if one is accidentally supplied, but configuring the base URL is clearer.
Omit `CLAUDE_DASH_TOKEN` only when the Proxy intentionally has no `AUTH_TOKEN`.

## Lifecycle and tool hook

Add the hook command to `~/.claude/settings.json`. Replace `<REPO_DIR>` with the
absolute path where this repository is installed:

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "PreToolUse": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "PostToolUse": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "PostToolUseFailure": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "TaskCreated": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "TaskCompleted": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "StopFailure": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "PostModelSwitch": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "SessionEnd": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}]
  }
}
```

If `settings.json` already has a `hooks` section, merge these event entries into
it instead of replacing unrelated hooks. Make the script executable:

```bash
chmod +x <REPO_DIR>/scripts/claude-dashboard-hook.py
```

The hook sends only sanitized fields such as project name, tool name, a
project-relative target, task counters, and lifecycle state. It does not send
prompts, assistant output, tool output, cookies, tokens, shell commands, or
absolute paths. It catches failures and exits successfully so a down Proxy does
not block Claude Code.

The repository also contains `scripts/claude-state-hook.sh` for older
installations. It sends the legacy `start`/`beat`/`stop` query events; new setups
should use the Python hook above so lifecycle state and sanitized tool metadata
share one integration path.

## Model and context tokens

The Thinking screen gets Model and Tokens from Claude Code's structured status-line
JSON. Keep the existing status-line command and wrap it with the adapter:

```json
{
  "statusLine": {
    "type": "command",
    "command": "/usr/bin/python3 <REPO_DIR>/scripts/claude-dashboard-statusline.py -- <existing status-line command and args>"
  }
}
```

The wrapper forwards the same stdin to the existing status-line command and
preserves its stdout, stderr, and exit code. It sends metrics concurrently and
waits briefly for the network, so the visible Claude Code status line remains the
source of truth for Claude Code itself.

`contextTokens` is the latest confirmed context snapshot. It is not a live count
of tokens while a model is streaming. The dashboard marks old metrics as stale;
that is preferable to showing an invented value.

### Without a status line (Claude desktop app)

The Claude desktop app does not run `statusLine` commands, so the wrapper never
sends metrics there. As a fallback, the lifecycle hook reads the tail of the
session transcript after `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, and
`Stop`, and sends a metrics event with the latest main-chain assistant turn:

- `model`: the model ID, shortened (for example `Opus 5.5`).
- `contextTokens`: `input_tokens + cache_creation_input_tokens +
  cache_read_input_tokens + output_tokens`.

`contextWindow` and `contextPct` are not in the transcript and stay `0` on this
path. The Thinking screen does not use them. When the status line also runs,
both paths report the same session and the newest value wins.

## Verify the live path

1. Start Claude Code from the same shell that contains the two environment variables.
2. Run an authenticated request:

   ```bash
   curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
     http://<proxy-host>:8787/status
   ```

3. Submit a prompt or invoke a tool and repeat the request.
4. Confirm `state`, `updatedAgoSec`, `model`, `contextTokens`, and
   `metricsAvailable` change as expected.
5. Only then check the ESP32 display.

For a sanitized delivery diagnostic, set `CLAUDE_DASH_DEBUG=1`. The scripts log
only an error type, never URLs, tokens, or response bodies.

## Common causes of blank fields

- `CLAUDE_DASH_URL` or `CLAUDE_DASH_TOKEN` was set in a different shell/GUI
  environment than the one that launched Claude Code.
- The hook was added to the wrong `settings.json`, or Claude Code was not restarted.
- The status-line command was replaced instead of wrapped, so no metrics reached
  the Proxy.
- The device is using legacy direct-cookie mode; that mode has no live activity.
- `/status` is changing, but `metricsAvailable` is false because the status-line
  command does not emit the expected structured JSON.
