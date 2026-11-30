# First-time installation

This guide takes a new user from an empty checkout to a working
LILYGO T-Display S3. The recommended path keeps Claude credentials on a separate
Python Proxy host and uses the ESP32 only as a read-only display.

## 1. Prerequisites

- LILYGO T-Display S3 (ESP32-S3 N16R8, built-in ST7789 display).
- USB-C data cable. Charge-only cables cannot flash the board.
- VS Code with the PlatformIO extension, or PlatformIO CLI.
- A WiFi network reachable by both the ESP32 and the Proxy host.
- Claude Code signed in with a Claude subscription if usage data is required.
- Python 3.10+ for the Proxy and its tests. The Proxy itself uses only the Python
  standard library.

For a remote device, also prepare a private HTTPS reverse proxy or a host-level
Tailscale Funnel. The ESP32 does not run a Tailscale client.

## 2. Get the source and build once

Replace `<repository-url>` with the URL of the public repository:

```bash
git clone <repository-url>
cd ESP32-claude-usage-display-v3
pio run
```

The first build downloads the ESP32 toolchain and libraries declared in
`platformio.ini`.

## 3. Find the upload port and flash

Keep the board connected and list ports before uploading:

```bash
pio device list
pio run -t upload --upload-port <detected-port>
pio device monitor -b 115200
```

On macOS the port often looks like `/dev/cu.usbmodemXXXX`, but the suffix can
change after reconnecting or entering bootloader mode. Always use the current
value from `pio device list`; do not copy a port from another machine or an old
terminal command.

If PlatformIO says that the port does not exist, reconnect the USB cable, close
serial monitors, check that the board appears in `pio device list`, and rerun the
upload with the new port. See [Troubleshooting](troubleshooting.md#upload-port-is-missing-or-busy).

## 4. Open the device portal

After the first boot, the board creates:

| Item | Default |
| --- | --- |
| WiFi AP | `ESP32-Claude-Dashboard` |
| AP password | `dashboard1` |
| Portal | `http://192.168.4.1` |

1. Join the AP from a phone or computer.
2. Open `http://192.168.4.1`.
3. Add at least one station WiFi network.
4. Change the AP password before using the device in a shared location.
5. Save and restart when the portal asks for it.

The AP remains available after the ESP32 joins station WiFi. The portal is
intentionally restricted to requests arriving through the device AP; opening its
LAN address returns HTTP 403.

## 5. Start the Proxy

The Proxy should run on a host that stays online, such as a Mac, Linux server,
Raspberry Pi, or NAS. For systemd, API details, and credential
recovery, see [Proxy operations](../proxy/README.md).

For a quick local test on macOS/Linux:

```bash
cd proxy
export CREDENTIALS_FILE=/path/to/.credentials.json
export AUTH_TOKEN="$(openssl rand -hex 32)"
python3 claude_usage_proxy.py
```

The credential must be the **Claude subscription OAuth object** used by Claude
Code's `/usage` command, containing `accessToken`, `refreshToken`, and `expiresAt`.
Do not substitute a `claude setup-token`; that inference-scoped token normally
gets HTTP 403 from the usage endpoint.

## 6. Verify the Proxy before touching the device

From the Proxy host, or another allowed client:

```bash
curl -sS http://<proxy-host>:8787/health
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/usage
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/status
```

Expected `/usage` fields include `valid`, `fiveHour`, `sevenDay`, and
`fetchedAt`. Expected `/status` fields include `state`, `model`, `contextTokens`,
`metricsAvailable`, and `metricsAgeSec`.

If `valid` is false or `stale` is true, fix the Proxy credential/upstream issue
first. The ESP32 cannot make an invalid upstream response correct.

## 7. Configure the ESP32 connection

In the device portal, use the complete usage endpoint, including `/usage`:

```text
http://192.168.1.10:8787/usage
https://<node>.<tailnet>.ts.net/usage
```

Set **Proxy Bearer Token** to the same value as the Proxy's `AUTH_TOKEN`. Leave
**Claude Cookie Header** empty when using Proxy mode, then save and restart.

The firmware derives the sibling `/status` endpoint automatically. There is no
need to flash the ESP32 again after changing Proxy Python code or documentation.

## 8. Add live Claude Code status (optional)

Usage percentages and live activity are separate data paths. Usage can work while
Thinking/Model/Tokens remain blank if the hooks or status-line wrapper are absent.
Follow [Claude Code hooks](claude-code-hooks.md) to configure:

```bash
export CLAUDE_DASH_URL=http://<proxy-host>:8787
export CLAUDE_DASH_TOKEN=<AUTH_TOKEN>
```

Then configure the hook in `~/.claude/settings.json` and wrap the existing
status-line command. The hook sends lifecycle/tool state; the wrapper sends the
latest structured model/context metrics. Both are fail-open and must not block
Claude Code.

## 9. First successful result

The expected sequence is:

1. `/health` reports the running Proxy.
2. Authenticated `/usage` reports a recent `fetchedAt`.
3. Authenticated `/status` changes after a Claude Code prompt or tool event.
4. The ESP32 shows usage after its refresh interval, and Thinking/Working during
   an active Claude Code session.

The first HTTPS request can briefly show a Proxy error while the ESP32 waits for
NTP time synchronization. Allow roughly 15–30 seconds after boot.

## Updating later

- Firmware change: rebuild and flash with the current port.
- Proxy or hook change: restart/reload only the Proxy or Claude Code process as
  appropriate; a firmware reflash is not required.
- macOS LaunchAgent Proxy: use `launchctl kickstart -k
  "gui/$(id -u)/com.tingfang.claude-usage-proxy"`, then check `/health` and logs.
- If OAuth refresh returns HTTP 429, use the browser-login recovery described in
  [Proxy token renewal](../proxy/README.md#token-renewal--recovery); do not restart
  repeatedly.
