# Claude Usage Proxy

A small Python proxy (standard library only) that queries Anthropic's OAuth usage
endpoint — the same data source as Claude Code's `/usage` command — and serves the
result as slim JSON for the ESP32 dashboard. A background single-flight poller and
the Claude Code status-line feed update one last-good snapshot, so device requests
never fan out into duplicate upstream requests. Your Claude credentials stay on
this host; clients only ever see utilization percentages and reset timestamps.

> **Compliance note:** Anthropic's usage policy restricts OAuth tokens from
> Free/Pro/Max plans to Claude Code and Claude.ai. A third-party tool polling this
> endpoint is a ToS grey area. Run it only for your own account, read-only, with
> deliberate throttling and backoff — at your own risk.

## Credentials

The proxy needs the **subscription OAuth token** (access + refresh) — the same one
Claude Code's `/usage` command uses.

> **`claude setup-token` does not work for this.** That long-lived static token
> (`<inference-token>`, set via `STATIC_ACCESS_TOKEN`) is scoped to inference, and the
> usage endpoint rejects it with **HTTP 403**. It's supported by the proxy for
> completeness, but for `/usage` you need the subscription token below.

### Recommended on macOS — read Claude Code's Keychain item (default)

When the proxy runs on the **same Mac** as Claude Code, it needs no exported file.
With `CREDENTIALS_SOURCE=auto` (the default) on macOS it re-reads the
`Claude Code-credentials` Keychain item on every poll, the same way
[Syrtis](https://github.com/Nanako0129/syrtis) does:

- Claude Code keeps that item fresh as you use it; the proxy picks up each rotation
  within one poll and clears any rate-limit backoff tied to the old token.
- The proxy refreshes the token **only when it is actually expiring**, never 2 h early,
  so the two clients don't rotate a shared refresh token out from under each other.
  A refresh it does perform is written back to the same item (same account, `-U`,
  every other key preserved), and is skipped if Claude Code changed the item meanwhile.
- `POST /credentials` is refused in this mode (409): the item itself is the source.

macOS may ask once whether `security` may read the item; choose **Always Allow**.
Set `CREDENTIALS_SOURCE=file` to keep the exported-file flow below.

### `credentials.json` (Linux, or `CREDENTIALS_SOURCE=file`)

On a machine that has Claude Code, sign in with your subscription:

```bash
claude auth login --claudeai
claude auth status          # expect "loggedIn": true
```

Then get a `.credentials.json` (`{"claudeAiOauth":{"accessToken":…,"refreshToken":…}}`):

- **Linux:** it's already a file at `~/.claude/.credentials.json`.
- **macOS:** the token lives in the **Keychain**, not a file (`claude /login` won't
  create one). Export it:
  ```bash
  security find-generic-password -s "Claude Code-credentials" -w > credentials.json
  ```
  (Click **Allow** on the Keychain prompt.)

Point `CREDENTIALS_FILE` at the file. The proxy refreshes the access token itself,
so it needs **write access** to persist rotated tokens.

## Token renewal & recovery

The subscription **access token expires ~every 8 h**. In Keychain mode Claude Code
renews it and the proxy just re-reads it. In file mode the proxy *tries* to renew it
on its own using the refresh token — proactively `REFRESH_LEAD` (2 h) before expiry,
while the current token is still a valid fallback. When that works, it's autonomous.
The recovery flow below applies to file mode.

> **Observed behavior:** the refresh-token grant at
> `platform.claude.com/v1/oauth/token` can return a persistent **429** for
> third-party clients. The duration and recovery behavior are controlled by the
> upstream service and can change. Stop retrying aggressively and do not
> restart/rebuild the add-on repeatedly; each restart can discard the in-memory
> token and trigger another refresh attempt. Check the Proxy log and use the
> recovery flow below when necessary.

**Recovery — push a fresh token (one command).** A **browser** login
(`claude auth login --claudeai`) uses a different browser-login grant and can obtain
a fresh token, typically valid for roughly 8 h. The proxy exposes **`POST /credentials`**
to install such a token instantly — it writes the credentials file **and** updates the in-memory cache,
so no restart and no refresh call is needed:

```bash
# macOS — token lives in the Keychain
security find-generic-password -s "Claude Code-credentials" -w \
  | curl -fsS -X POST "$PROXY_URL/credentials" \
      -H "Authorization: Bearer $PROXY_TOKEN" --data-binary @-
```

`../scripts/refresh-token.sh` wraps this (checks the Keychain token's expiry, re-runs the
browser login only if it's stale, then pushes) — set `PROXY_URL`/`PROXY_TOKEN` and run
it whenever the display is frozen. If the refresh limit ever clears, auto-refresh
resumes on its own with no change needed.

`POST /credentials` requires the same `AUTH_TOKEN` Bearer as `/usage`, is refused in
`STATIC_ACCESS_TOKEN` and Keychain modes, and never echoes the token back (it returns only
`{ok, persisted, expiresInMin, keys}`).

## Run

**macOS/Linux systemd:** copy `claude_usage_proxy.py`, `status_model.py`, and
`usage_sync.py` into the same directory, then follow the comment header in
`claude-usage-proxy.service`.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `CREDENTIALS_SOURCE` | `auto` | `auto` (Keychain on macOS, file elsewhere), `keychain`, or `file` |
| `KEYCHAIN_SERVICE` | `Claude Code-credentials` | Keychain item read in Keychain mode |
| `CREDENTIALS_FILE` | `~/.claude/.credentials.json` | Subscription credentials JSON (file mode) |
| `AUTH_TOKEN` | *(empty)* | Bearer token for `/usage`, `/status`, `/state`, and `/credentials`; if empty, only private/loopback clients are served |
| `POLL_SECONDS` | `60` | Background credential check and usage refresh interval |
| `MIN_FETCH_SECONDS` | `50` | Minimum gap between real OAuth usage requests, including forced refreshes |
| `STALE_SECONDS` | `120` | Observation age after which `/usage` marks the window stale |
| `STATE_FILE` | `$XDG_STATE_HOME/claude-usage-proxy/usage-snapshot.json` | Private atomic last-good snapshot (`~/.local/state/...` when XDG is unset) |
| `REFRESH_WAIT_SECONDS` | `3` | Maximum time an HTTP force refresh waits for the shared in-flight request |
| `BACKOFF_429` | `300` | On a 429 from the **usage** endpoint without a `Retry-After` / reset header, seconds to leave it alone (the header wins when present) |
| `REFRESH_BACKOFF` | `14400` | On a 429 from the **token-refresh** endpoint, seconds to back off. Its rate limit is a rolling window, so long backoff (4 h) lets it drain instead of being kept alive by frequent retries |
| `REFRESH_LEAD` | `7200` | File mode: renew the access token this many seconds **before** it expires, while the current one is still a valid fallback (2 h) — see Token renewal. Keychain mode ignores it |
| `USER_AGENT` | *(detected)* | Upstream User-Agent; default `claude-code/<version>` from `claude --version`, else `claude-code/2.1.0` |
| `STATIC_ACCESS_TOKEN` | *(empty)* | Static token as-is (skips file + refresh); **403s on the usage endpoint — see Credentials** |
| `ACTIVITY_TTL` | `600` | Seconds a Thinking/Working session may remain silent before it expires (covers interruption without a terminal hook) |
| `TERMINAL_TTL` | `60` | Seconds completed/error sessions remain available from `/status`; the device latches Error until dismissed |
| `PORT` / `BIND` | `8787` / `0.0.0.0` | Listen port / address |

## Immediate refresh (`GET /usage?force=1`)

A normal `GET /usage` only reads the merged last-good state and may wake the
background poller when data is stale. Adding `?force=1` joins or starts the same
single-flight refresh used by the poller, waits at most three seconds, and still
respects `MIN_FETCH_SECONDS`. Repeated device polls and refresh-button presses
therefore cannot create parallel upstream traffic.

## Response format (`GET /usage`)

```json
{
  "valid": true,
  "model": "",
  "fiveHour":     {"available": true, "utilization": 34, "resetsAt": "2026-07-04T18:00:00Z", "source": "oauth", "observedAt": 1783180991, "dataAgeSec": 30, "stale": false},
  "sevenDay":     {"available": true, "utilization": 12, "resetsAt": "2026-07-08T00:00:00Z", "source": "statusline", "observedAt": 1783181001, "dataAgeSec": 20, "stale": false},
  "sevenDayOpus": {"available": false, "utilization": 0, "resetsAt": ""},
  "fetchedAt": "2026-07-04T16:03:11Z",
  "nextRefreshSec": 412,
  "refreshState": "ready",
  "lastRefreshAt": 1783180991,
  "lastRefreshError": null,
  "activity": "running"
}
```

`activity` is `"running"`, `"idle"` or `"unknown"` (no hook has reported yet) and is
always live — it is never served from the usage cache.

Each window is selected independently by newest observation (status-line wins an
exact timestamp tie). At its reset time the old window becomes unavailable rather
than showing a previous-cycle percentage. On upstream errors the proxy serves the
last known result with `"stale": true` instead of passing the error through. On **HTTP 429** it also stops touching
upstream (even on `?force=1`) until the `Retry-After` / `BACKOFF_429` window
passes, so a rate-limit cooldown can't snowball into repeated hits.

`GET /health` also reports `snapshotLoaded`, `credentialState`,
`lastSuccessAgeSec`, and `retryInSec`. It never includes credential contents or
raw upstream error bodies.

`GET /status` returns the independently refreshed live state:

```json
{
  "revision": 14,
  "state": "working",
  "project": "my-project",
  "tool": "Edit",
  "target": "src/main.cpp",
  "elapsedSec": 42,
  "tasks": {"done": 1, "total": 3},
  "activeCount": 2,
  "updatedAgoSec": 0,
  "model": "Opus 4.6",
  "contextTokens": 42840,
  "contextWindow": 200000,
  "contextPct": 21,
  "metricsAvailable": true,
  "metricsAgeSec": 4,
  "message": ""
}
```

`revision` only increases when the selected visible snapshot changes. This lets
the device show Done once and avoid reopening an already dismissed Error.

## Live Claude Code status (`POST /state`, `GET /status`)

`/usage` reports quota data; it does not say whether Claude Code is working right
now. The lifecycle hook and status-line adapter send sanitized events and metrics
to `/state`, while the ESP32 reads the selected snapshot from `/status`.

The complete `settings.json`, environment, Thinking/Model/Tokens explanation, and
verification flow now live in
[`docs/claude-code-hooks.md`](../docs/claude-code-hooks.md). Keep that document as
the user-facing integration reference so the hook configuration does not drift
from the scripts.

## Reachable remotely via Tailscale Funnel

```bash
tailscale funnel --bg 8787
tailscale funnel status   # prints the public https://<node>.<tailnet>.ts.net URL
```

`AUTH_TOKEN` is then **mandatory** — Funnel makes the port publicly reachable.
Without a token the private-only guard does kick in (Funnel terminates TLS locally
and proxies from `127.0.0.1`; the proxy reads the real client from
`X-Forwarded-For` and rejects public requests), but do not rely on it — a set
`AUTH_TOKEN` is the only real access control.

The ts.net URL has a valid Let's Encrypt certificate; the firmware verifies it
against its built-in ISRG Root X1.

> **Note:** the firmware's HTTPS certificate check needs the correct time. After
> boot the ESP32 only verifies successfully once NTP has synced (~15–30 s); until
> then it may briefly show "Proxy Error". This does not apply to `http://` LAN URLs.

