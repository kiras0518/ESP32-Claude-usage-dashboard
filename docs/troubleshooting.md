# Troubleshooting

Start with the HTTP endpoints. They separate an upstream/Proxy problem from a
WiFi, firmware, or live-status problem.

## Upload port is missing or busy

The port is discovered by the operating system and can change after reconnecting:

```bash
pio device list
pio run -t upload --upload-port <current-port>
```

On macOS, `/dev/cu.usbmodem14201` is only an example. If it no longer exists,
reconnect the board and use the newly listed `/dev/cu.usbmodemXXXX`. Close
PlatformIO serial monitor, Arduino Serial Monitor, `screen`, and other programs
that may hold the port. A data-capable USB cable is required.

## The AP or portal is not reachable

- Join `ESP32-Claude-Dashboard`, not the home WiFi, for the first setup.
- Browse to `http://192.168.4.1`.
- Temporarily disable a phone VPN/cellular fallback if it bypasses the AP.
- Confirm the board is powered and watch the serial monitor at 115200 baud.
- If the AP password was changed, use the saved password or reset the firmware
  settings from the portal.

The portal intentionally returns HTTP 403 through the station/LAN interface. Use
the device AP address for configuration.

## Proxy is offline

Check the Proxy host first:

```bash
curl -sS http://<proxy-host>:8787/health
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/usage
```

Then check that the ESP32 URL includes `/usage`, the host is reachable from the
configured WiFi, and the Portal's Proxy bearer token exactly matches `AUTH_TOKEN`.
For HTTPS, allow NTP synchronization after boot before judging the certificate.

## Usage stays at 0%, old, or stale

Inspect the JSON rather than the LCD first:

```bash
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/usage
```

- `valid: false`: credential or upstream request failed.
- `stale: true`: the Proxy returned its last known result after an upstream error.
- Old `fetchedAt`: the value is cached or the Proxy is in backoff.
- `0%` with a recent `fetchedAt` can be a real value when usage is below 1%.
- `nextRefreshSec` shows when the normal cache may be fetched again.

The Proxy refreshes usage in the background every 60 seconds by default
(`POLL_SECONDS`). A top-button long press requests `/usage?force=1`, but the
50-second `MIN_FETCH_SECONDS` floor and 429 backoff still apply. Do not
restart the Proxy repeatedly; that can discard the in-memory token and increase
OAuth refresh pressure.

## OAuth refresh returns HTTP 429

Logs such as:

```text
HTTP 429 from https://platform.claude.com/v1/oauth/token
```

mean the refresh-token grant is rate-limited. This is different from an ESP32
upload failure and does not require a firmware reflash. Keep the Proxy running and
use the browser-login recovery script:

```bash
export PROXY_URL=https://<proxy-host-or-public-url>
export PROXY_TOKEN=<AUTH_TOKEN>
./scripts/refresh-token.sh
```

The script reads the macOS Keychain credential (or ask the user to log in with
`claude auth login --claudeai`) and posts it to `/credentials` without restarting
the Proxy. On Linux, post the current `.credentials.json` instead. See
[Proxy token renewal](../proxy/README.md#token-renewal--recovery).

## Thinking, Model, or Tokens is blank

Usage and live status are independent. Verify:

```bash
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/status
```

During a Claude Code activity, `state` should be `thinking` or `working`. For
metrics, check `metricsAvailable`, `model`, `contextTokens`, and `metricsAgeSec`.
If state changes but metrics do not:

- In the terminal CLI, configure the status-line wrapper in
  [Claude Code hooks](claude-code-hooks.md).
- In the Claude desktop app, no status line runs. Make sure the hook script is
  current and is registered for `UserPromptSubmit`, `PreToolUse`,
  `PostToolUse`, and `Stop`; it reads metrics from the session transcript.

If neither changes, check that Claude
Code was launched with `CLAUDE_DASH_URL`/`CLAUDE_DASH_TOKEN`, the hook path is
correct, and Claude Code was restarted after editing `settings.json`.

Legacy direct-cookie mode cannot show live Claude Code status.

## HTTP 401/403 from `/usage`

- 401: the Proxy bearer token is missing or does not match `AUTH_TOKEN`.
- 403 from Anthropic: a `claude setup-token` or another inference-scoped token was
  supplied instead of the Claude subscription OAuth credential.
- 403 from the ESP32 portal: the request came through station/LAN instead of the
  device AP.

## HTTPS works after a delay

The firmware verifies HTTPS certificates and needs a correct clock. After a cold
boot, NTP may take about 15–30 seconds. A local `http://` URL does not have this
specific certificate-time dependency, but should remain LAN-only.

## macOS Proxy reload

If the Proxy is managed by the LaunchAgent label used by the example deployment:

```bash
launchctl kickstart -k "gui/$(id -u)/com.tingfang.claude-usage-proxy"
curl -sS http://127.0.0.1:8787/health
tail -n 30 ~/Library/Logs/claude-usage-proxy.log
```

Use the actual label and paths from your own LaunchAgent; do not copy credentials
or private paths into a public issue.
