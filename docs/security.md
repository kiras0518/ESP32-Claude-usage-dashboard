# Security and privacy

This project handles Claude subscription credentials, WiFi settings, and live
activity metadata. Treat the Proxy host and the ESP32 as sensitive devices.

## Keep secrets out of the repository

Never commit or paste into issues:

- `.credentials.json` or a macOS Keychain export;
- `accessToken` or `refreshToken`;
- Proxy `AUTH_TOKEN` or `CLAUDE_DASH_TOKEN`;
- a Claude browser Cookie header;
- WiFi passwords, AP passwords, `.env` files, or private Tailscale URLs.

Use placeholders such as `<AUTH_TOKEN>` and `<REPO_DIR>` in public examples. Set
credential files to mode `600`, restrict ownership to the Proxy user, and remove
temporary Keychain exports after use. The Proxy needs write access because OAuth
refresh can rotate the stored token.

## Three different credential types

| Credential | Used by | Never substitute it with |
| --- | --- | --- |
| Claude subscription OAuth object | Proxy `/usage` upstream request | `claude setup-token` |
| Proxy `AUTH_TOKEN` | ESP32/Claude Code clients calling Proxy | Claude OAuth token |
| Claude browser Cookie | Legacy direct-cookie ESP32 mode | Proxy bearer token |

`claude setup-token` is intended for inference and is normally rejected by the
subscription usage endpoint with HTTP 403.

## Network exposure

- Prefer a private LAN URL when the ESP32 and Proxy share a network.
- Use HTTPS for remote access. The firmware verifies HTTPS against its bundled
  certificate root and needs NTP time after boot.
- Set a strong, random `AUTH_TOKEN` before using Tailscale Funnel or any public
  reverse proxy. `/health` is intentionally unauthenticated and exposes liveness
  metadata only; do not treat it as an access-control check.
- The ESP32 setup portal is plain HTTP and is restricted to the device AP. Change
  the default `dashboard1` password immediately.
- Legacy direct-cookie mode stores a browser cookie on the ESP32 and uses relaxed
  TLS verification for the direct Claude request. Prefer Proxy mode.

## Data minimization

The hook normalizer sends only bounded, sanitized state: project name, tool name,
project-relative target, task counters, model, and context metrics. To recover
model and context metrics when no status line runs, it reads only the tail of
the local session transcript and extracts the model ID and four token counters
from the latest assistant turn. It does not send prompts, model output, tool
output, cookies, tokens, shell commands, transcript paths, or absolute paths. Hook and status-line delivery
fail open so a Proxy outage does not block Claude Code.

The Proxy returns normalized usage percentages, reset timestamps, and the live
status snapshot. It does not provide a Claude Code control channel.

## Before publishing

Review the complete tree for local configuration, credentials, generated artifacts,
and machine-specific absolute paths. In particular, decide whether the nested
`syrtis-main/` directory belongs in this repository; it is not required by the
dashboard build. Add the chosen root `LICENSE` and confirm that all public URLs,
repository names, and deployment examples point to the intended project.
