# Claude Usage Dashboard — LILYGO T-Display S3

English | [繁體中文](README.zh-TW.md)

![ESP32-S3](https://img.shields.io/badge/ESP32--S3-N16R8-blue?style=flat-square)
![PlatformIO](https://img.shields.io/badge/PlatformIO-Arduino-orange?style=flat-square)
![ST7789](https://img.shields.io/badge/ST7789-320x170_Color_LCD-white?style=flat-square)
![WiFi](https://img.shields.io/badge/WiFi-AP%2BSTA-teal?style=flat-square)

A read-only Claude dashboard for the **LILYGO T-Display S3**. It displays Claude
usage windows and sanitized Claude Code activity on the board's 320×170 LCD.

![Claude Usage Dashboard on the LILYGO T-Display S3](docs/tdisplay.jpg)

## What it does

- Displays 5-hour, 7-day, and optional 7-day Opus utilization.
- Shows **Thinking**, **Working**, **Done**, and **Stopped** states from Claude Code.
- Shows the current model and the latest status-line context-token snapshot when
  Claude Code supplies those metrics.
- Keeps the last successful usage result while the proxy is temporarily offline.
- Provides an AP-only setup portal at `http://192.168.4.1`.
- Supports a recommended Proxy mode and a legacy direct-cookie mode.

The device is read-only. It cannot approve permissions, answer questions, control
Claude Code, or send prompts to Anthropic.

## Recommended architecture

```text
Claude Code hooks/status line ──POST /state──┐
                                             ▼
Anthropic OAuth usage ──> Python Proxy ──HTTP(S)──> ESP32-S3 ──> LCD
                           /usage, /status       (usage + status only)

ESP32-S3 ──WiFi AP──> Browser at http://192.168.4.1
```

The Proxy keeps the Claude subscription credential on another host. The ESP32
stores only the Proxy URL and optional Proxy bearer token. Claude Code hooks send
bounded, sanitized activity data; prompts, responses, cookies, tokens, shell
commands, and absolute paths are not sent.

## First-time installation

Follow the complete [first-time installation guide](docs/installation.md):

1. Install PlatformIO and connect a LILYGO T-Display S3.
2. Build and flash the firmware using the port reported by `pio device list`.
3. Join the `ESP32-Claude-Dashboard` access point and open the setup portal.
4. Deploy the Python Proxy on a machine that can stay online.
5. Configure the Claude subscription OAuth credential and Proxy bearer token.
6. Add the Claude Code hooks and status-line wrapper if live status is wanted.
7. Enter the Proxy `/usage` URL and bearer token in the device portal.
8. Verify `/health`, authenticated `/usage`, and `/status` before troubleshooting
   the display.

For the smallest local setup, run the Proxy on the same LAN as the ESP32. For
remote access, place it behind a private HTTPS reverse proxy or a host-level
Tailscale Funnel.

## Documentation map

| Document | Use it for |
| --- | --- |
| [Installation](docs/installation.md) | First install, flashing, portal, Proxy, and verification |
| [Proxy operations](proxy/README.md) | Credentials, endpoints, deployment, cache, refresh, and API JSON |
| [Claude Code hooks](docs/claude-code-hooks.md) | Thinking/Working state, model, tokens, and `settings.json` |
| [Legacy cookie mode](docs/legacy-cookie-mode.md) | Advanced fallback, limitations, and cookie removal |
| [Device reference](docs/device-reference.md) | Screens, buttons, portal settings, and portal API |
| [Troubleshooting](docs/troubleshooting.md) | Upload, WiFi, 0%, stale data, HTTP 429, and live status failures |
| [Security](docs/security.md) | OAuth credentials, bearer tokens, cookies, and public exposure |

## Hardware and supported firmware target

The tested target is **LILYGO T-Display S3**, ESP32-S3 N16R8, with its built-in
ST7789 320×170 display. No external wiring is required. The board definition,
display pins, buttons, and PlatformIO environment are in
[`platformio.ini`](platformio.ini) and [`src/config/config.h`](src/config/config.h).

Other ESP32 boards are not drop-in replacements because the firmware depends on
the board's display wiring, ESP32 WiFi/TLS, FreeRTOS, and Preferences behavior.

## Data paths and limitations

| Mode | Usage source | Live Claude Code status | Security |
| --- | --- | --- | --- |
| Proxy (recommended) | Proxy fetches `https://api.anthropic.com/api/oauth/usage` | Yes, through `/state` and `/status` | OAuth credential stays on Proxy host |
| Direct cookie (legacy) | Device calls `claude.ai` directly | No | Browser cookie is stored on the ESP32; TLS verification is relaxed |

Usage percentages are the values returned by Anthropic's usage endpoint. A value
of `0%` can be legitimate when the endpoint reports less than one percent, but a
stale result, an invalid credential, or a rate-limit backoff can also make the
display look unchanged. Check `valid`, `stale`, and `fetchedAt` in `/usage` before
changing firmware.

A background poller in the Proxy refreshes usage every 60 seconds by default
(`POLL_SECONDS`), and the device polls the Proxy every 30 seconds. The device's
top-button long press requests `/usage?force=1`, but the Proxy still enforces a
50-second minimum between real OAuth requests (`MIN_FETCH_SECONDS`) and upstream
backoff. Repeated restarts do not bypass OAuth
rate limits.

## Development

```bash
pio run
pio device list
pio run -t upload --upload-port <detected-port>
pio device monitor -b 115200
```

Python tests:

```bash
python3 -m unittest discover -s scripts -p 'test_*.py'
cd proxy && python3 -m unittest discover -s . -p 'test_*.py'
```

See [Troubleshooting](docs/troubleshooting.md) for missing upload ports and
localhost socket restrictions in sandboxed test environments.

## Security and public-release status

Do not commit `.credentials.json`, Keychain exports, `AUTH_TOKEN`, Claude cookies,
or `.env` files. Use a strong, separate Proxy bearer token and change the default
device AP password immediately. Read [Security](docs/security.md) before exposing
the Proxy through Tailscale Funnel or another public HTTPS reverse proxy.

The repository currently contains development-only local files and a nested
`syrtis-main/` reference directory. Review those before the first public push;
the reference project is not required to build this dashboard. Add and verify the
intended `LICENSE` file before publishing if this project is to be released under
MIT or another license.

## License

The intended license has not yet been committed as a root `LICENSE` file. Choose
and add the public license before the first release.
