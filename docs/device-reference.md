# Device reference

## Display states

| Screen | Shown when |
| --- | --- |
| **Idle** | No live Claude Code activity; shows primary 5-hour or fallback 7-day usage |
| **Thinking** | Claude is processing a prompt; shows elapsed time, context tokens, and model |
| **Working** | A tool is running; shows tool, target, task progress, and elapsed time |
| **Done** | A session completed; shown briefly as an acknowledgement |
| **Stopped** | Claude Code reports an error/failure; dismiss with a button |
| **Usage** | Manual detail page with 5-hour, 7-day, and optional Opus rows |
| **Offline** | Configured Proxy is unreachable; last usage data is retained |
| **Sleep** | Manual sleep or ten minutes without interaction |

Proxy mode labels the idle screen `READY`. Legacy direct-cookie mode labels it
`NO LIVE STATUS` because that path has no Claude Code activity feed.

## Physical buttons

| Button | Short press | Hold for one second |
| --- | --- | --- |
| Top / KEY (GPIO 14) | Toggle the Usage detail screen | Force an immediate usage refresh |
| Bottom / BOOT (GPIO 0) | Sleep or wake the display | Cycle brightness: 100% → 60% → 25% → 5% |

Holding both buttons suppresses the individual button actions. Sleep temporarily
uses 5% backlight and restores the selected brightness after wake. New live
Thinking/Working activity brings the display back to the main view.

## Portal settings

The portal is served at `http://192.168.4.1` and accepts requests only through the
device AP. Secret values are write-only and are not returned by `GET /api/settings`.

| Setting | Default / limits | Purpose |
| --- | --- | --- |
| WiFi Networks | Up to four slots | Station networks; strongest configured network is selected |
| Usage Proxy URL | Empty | Full `/usage` endpoint; empty selects legacy cookie mode |
| Proxy Bearer Token | Empty | Optional Proxy `AUTH_TOKEN`; never echoed by the portal |
| Claude Cookie Header | Empty | Browser Cookie for legacy mode; never echoed |
| Refresh Interval | 30,000 ms; 5,000–3,600,000 ms | Device usage polling interval |
| AP Password | `dashboard1`; minimum 8 characters | Password for the device AP |
| Primary % | Enabled | Show 5-hour or fallback 7-day percentage |
| Progress Bar | Enabled | Show usage bars; Working task progress is always shown |
| 7-day % | Enabled | Show the 7-day row on the detail screen |
| 7-day Opus % | Disabled | Show the 7-day Opus row when available |
| Reset Time | Enabled | Show reset countdowns |

## Portal API

All routes below require an AP-origin request:

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/` | Portal HTML |
| `GET` | `/api/settings` | Current non-secret settings |
| `POST` | `/api/settings` | Validate and save settings |
| `GET` | `/api/status` | Current usage, dashboard state, and screen |
| `POST` | `/api/refresh` | Request an immediate device fetch |
| `POST` | `/api/reset` | Restore firmware defaults |
| `POST` | `/api/restart` | Restart after a short delay |

The Proxy API is documented in [`proxy/README.md`](../proxy/README.md):
`/health`, `/usage`, `/status`, `/state`, and `/credentials`.
