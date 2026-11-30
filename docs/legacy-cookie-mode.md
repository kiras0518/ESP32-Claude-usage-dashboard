# Legacy direct-cookie mode

Proxy mode is strongly recommended. Use this mode only when a Proxy host is not
possible and you accept that the browser session credential will be stored on the
ESP32.

## What changes

- Leave **Usage Proxy URL** empty in the device portal.
- Put the complete browser `Cookie` request header in **Claude Cookie Header**.
- The firmware discovers the organization ID from `claude.ai` and calls its usage
  endpoint directly.
- Claude Code hooks, Thinking/Working, Model, and Tokens are not available.
- The direct request uses relaxed TLS verification; do not use this mode on an
  untrusted network.

## Configure

1. Sign in to <https://claude.ai> in a desktop browser.
2. Open developer tools and select the **Network** tab.
3. Reload the page and select a request to `claude.ai`.
4. Copy the complete **Request Headers → Cookie** value.
5. Join `ESP32-Claude-Dashboard` and open `http://192.168.4.1`.
6. Paste the value into **Claude Cookie Header** and leave **Usage Proxy URL** empty.
7. Save and restart the device.

Never paste a cookie into an issue, chat, screenshot, or public documentation.
Treat it as an active browser session credential.

## Remove or rotate it

- Clear **Claude Cookie Header** in the portal and save/restart.
- Sign out of Claude in the browser or revoke the session from the account's
  security/session controls.
- If the device is lost or exposed, rotate the session immediately and change the
  device AP password.

If the direct request stops working, do not assume a firmware problem. The cookie
may have expired or been revoked; Proxy mode is the safer recovery path.
