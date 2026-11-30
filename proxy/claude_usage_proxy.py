#!/usr/bin/env python3
"""Claude usage proxy for the ESP32 dashboard.

Polls Anthropic's OAuth usage endpoint (the same data source as Claude
Code's /usage command), handles access-token refresh, caches the result,
and serves it as the exact JSON schema the ESP32 firmware expects.

The Claude OAuth credentials never leave this host — clients only ever
see utilization percentages and reset timestamps.

Endpoints:
    GET  /usage        normalized usage JSON (Bearer auth if AUTH_TOKEN is set)
    POST /credentials  install a fresh subscription token (Bearer auth). Writes
                       the credentials file AND updates the in-memory cache, so it
                       takes effect immediately — no restart, and without calling
                       the (rate-limited) refresh endpoint. Use it to drop in a
                       token from a browser login elsewhere when auto-refresh is
                       stuck at 429. See scripts/refresh-token.sh.
    POST /state       sanitized Claude Code hook events (Bearer auth)
    GET  /status      live dashboard state, independent of the usage cache
    GET  /health       liveness probe, no auth

Environment:
    ACTIVITY_TTL         seconds a session stays "running" without a new hook
                         event before it is considered finished — covers an
                         interrupted run, where Claude Code fires no Stop hook
                         (default 600)
    PORT                 listen port                     (default 8787)
    BIND                 listen address                  (default 0.0.0.0)
    AUTH_TOKEN           required Bearer token for /usage. If unset, only
                         private/loopback clients are served; Funnel-forwarded
                         public requests are still rejected (real client is
                         read from X-Forwarded-For, trusted only from a
                         loopback peer). Set it anyway when exposing via Funnel.
    CREDENTIALS_SOURCE   auto | keychain | file (default auto: keychain on macOS,
                         file elsewhere). Keychain mode re-reads Claude Code's item
                         every poll and refreshes only an expiring token
    KEYCHAIN_SERVICE     Keychain item name              (default "Claude Code-credentials")
    CREDENTIALS_FILE     Claude Code credentials JSON    (default ~/.claude/.credentials.json)
    STATIC_ACCESS_TOKEN  use this token as-is, skip file + refresh; 403s on the
                         usage endpoint (inference-scoped) — use credentials file
    POLL_SECONDS         background refresh interval              (default 60)
    MIN_FETCH_SECONDS    floor between all real OAuth fetches      (default 50)
    STALE_SECONDS        observation freshness threshold           (default 120)
    STATE_FILE           private atomic last-good snapshot path
    BACKOFF_429          backoff after a usage-endpoint 429 without Retry-After
                         (default 300)
    REFRESH_BACKOFF      backoff after a token-refresh 429 (default 14400 = 4 h; its
                         rolling-window limit needs long rests to drain and clear)
    REFRESH_LEAD         file mode: renew the access token this many seconds before
                         expiry, while it's still a valid fallback (default 7200 = 2 h)
    USER_AGENT           upstream User-Agent (default: claude-code/<installed version>,
                         else claude-code/2.1.0)
    OAUTH_CLIENT_ID      client id for token refresh
                         (default: Claude Code's public client id)

Compliance note: Anthropic's usage policy restricts OAuth tokens from
Free/Pro/Max plans to Claude Code and Claude.ai. Polling this endpoint
from a third-party tool is a ToS grey area — run this for your own
account, at your own risk, read-only, and at gentle intervals.
"""

import hashlib
import hmac
import json
import shutil
import subprocess
import os
import random
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from status_model import StatusStore
from usage_sync import SnapshotStore, SnapshotWriter, UsageMerger

PROXY_VERSION = "1.6.0"   # shown at startup, in /health, and the Server header

# ── Configuration ────────────────────────────────────────────────────

PORT             = int(os.environ.get("PORT", "8787"))
BIND             = os.environ.get("BIND", "0.0.0.0")
AUTH_TOKEN       = os.environ.get("AUTH_TOKEN", "").strip()
CREDENTIALS_FILE = Path(os.environ.get(
    "CREDENTIALS_FILE", str(Path.home() / ".claude" / ".credentials.json")))
STATIC_TOKEN     = os.environ.get("STATIC_ACCESS_TOKEN", "").strip()


def _resolve_credentials_source(value: str, platform: str) -> str:
    """`auto` reads Claude Code's own Keychain item on macOS, the file elsewhere."""
    value = (value or "auto").strip().lower()
    if value in ("file", "keychain"):
        return value
    return "keychain" if platform == "darwin" else "file"


# Where the subscription OAuth credentials live. In keychain mode the proxy
# re-reads Claude Code's Keychain item on every poll, so Claude Code's own token
# rotation is picked up instead of the proxy holding a diverging copy.
CREDENTIALS_SOURCE = _resolve_credentials_source(
    os.environ.get("CREDENTIALS_SOURCE", "auto"), sys.platform)
KEYCHAIN_SERVICE = os.environ.get("KEYCHAIN_SERVICE", "Claude Code-credentials")
SECURITY_BIN     = "/usr/bin/security"
KEYCHAIN_TIMEOUT = 25   # seconds; a first-use Keychain prompt waits on the user
CACHE_SECONDS    = max(60, int(os.environ.get("CACHE_SECONDS", "600")))
# Floor for /usage?force=1 — the smallest gap between real upstream fetches even
# when a client forces a refresh, so a mashed refresh button can't hit the limit.
MIN_FETCH_SECONDS = max(10, int(os.environ.get(
    "MIN_FETCH_SECONDS", os.environ.get("FORCE_MIN_SECONDS", "50"))))
# Backward-compatible name for existing deployments/tests.
FORCE_MIN_SECONDS = MIN_FETCH_SECONDS
POLL_SECONDS      = max(MIN_FETCH_SECONDS, int(os.environ.get("POLL_SECONDS", "60")))
STALE_SECONDS     = max(30, int(os.environ.get("STALE_SECONDS", "120")))
REFRESH_WAIT_SECONDS = max(0.1, float(os.environ.get("REFRESH_WAIT_SECONDS", "3")))
# On HTTP 429, don't touch upstream again for this long (unless the response's
# Retry-After header asks for more) — keeps a rate-limit cooldown from snowballing.
BACKOFF_429      = max(60, int(os.environ.get("BACKOFF_429", "300")))
BACKOFF_MAX      = 6 * 3600  # never back off longer than this, even if told to
# How long to wait before re-trying a token refresh that got 429'd. The refresh
# endpoint's rate limit is a rolling window, so frequent retries keep it alive —
# back off HARD (4 h) so it can drain and clear. This does NOT slow the display:
# data freshness is CACHE_SECONDS, and REFRESH_LEAD renews the token early while
# the current one is still valid, so refreshes only fail visibly if the endpoint
# is actually limited (and then retrying sooner wouldn't help anyway).
REFRESH_BACKOFF  = min(BACKOFF_MAX, max(60, int(os.environ.get("REFRESH_BACKOFF", "14400"))))
# Refresh the access token this many seconds BEFORE it expires, while the current
# one is still a valid fallback — gives several retry chances so a transient
# refresh hiccup never leaves us with an expired token (no manual re-login needed).
REFRESH_LEAD     = max(60, int(os.environ.get("REFRESH_LEAD", "7200")))   # 2 h
# A session that was marked running but then went silent (interrupt, crash — no
# Stop hook fires) is treated as finished after this long.
ACTIVITY_TTL     = max(30, int(os.environ.get("ACTIVITY_TTL", "600")))
TERMINAL_TTL     = max(10, int(os.environ.get("TERMINAL_TTL", "60")))
USER_AGENT_FALLBACK = "claude-code/2.1.0"
# Empty → detected from `claude --version` at startup (see detect_user_agent).
USER_AGENT       = os.environ.get("USER_AGENT", "").strip() or USER_AGENT_FALLBACK
CLIENT_ID        = os.environ.get(
    "OAUTH_CLIENT_ID", "9d1c250a-e61b-44d9-88ed-5944d1962f5e")

USAGE_URL   = "https://api.anthropic.com/api/oauth/usage"
# Claude Code's current OAuth refresh endpoint. Keep the body form-encoded as
# Claude's client does; the older console endpoint/JSON variant can return 429
# even when the same credentials still work for the usage endpoint.
REFRESH_URL = "https://platform.claude.com/v1/oauth/token"
BETA_HEADER = "oauth-2025-04-20"

_state_home = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
STATE_FILE = Path(os.environ.get(
    "STATE_FILE", str(_state_home / "claude-usage-proxy" / "usage-snapshot.json")))

# ── Logging ──────────────────────────────────────────────────────────

def log(msg: str) -> None:
    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


# The merger is the authoritative last-good state.  OAuth and status-line
# observations both update it; HTTP handlers only read it.
_merger = UsageMerger()
_snapshot_store = SnapshotStore(STATE_FILE)
_snapshot_loaded = False
_snapshot_writer = None


def _schedule_snapshot():
    if _snapshot_writer is not None:
        _snapshot_writer.schedule()

# A wake-up asks the background loop to re-check credentials/state.  It does
# not itself bypass either rate-limit backoff or the minimum fetch interval.
_refresh_wakeup = threading.Event()
_refresh_stop = threading.Event()
_refresh_thread = None
_refresh_condition = threading.Condition()
_refresh_inflight = False
_last_fetch_started = 0.0
_refresh_state = {
    "state": "idle", "last_refresh_at": 0.0,
    "last_success_at": 0.0, "last_error": None,
}

# ── OAuth credential handling ────────────────────────────────────────

_cred_lock = threading.Lock()
_oauth_cache: dict = {"data": None,          # in-memory creds, so a file-write failure
                                             # can't force a refresh on every request
                      "refresh_after": 0.0,  # don't attempt another refresh before this
                      "signature": None}


# ── macOS Keychain (Claude Code's own credential item) ──

def _credentials_label() -> str:
    if CREDENTIALS_SOURCE == "keychain":
        return f"Keychain item '{KEYCHAIN_SERVICE}'"
    return str(CREDENTIALS_FILE)


def _run_security(args):
    return subprocess.run([SECURITY_BIN, *args], capture_output=True, text=True,
                          timeout=KEYCHAIN_TIMEOUT, check=False)


def _decode_security_hex(text: str):
    """`security -w` prints the value as lowercase hex when any byte is outside
    printable ASCII. Decode only a rendering that rule could have produced."""
    if not text or len(text) % 2 or any(c not in "0123456789abcdef" for c in text):
        return None
    raw = bytes.fromhex(text)
    if all(0x20 <= b <= 0x7E for b in raw):
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _keychain_read_raw() -> str:
    try:
        result = _run_security(["find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"])
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OSError(f"Keychain read failed ({type(error).__name__})") from None
    if result.returncode != 0:
        raise OSError(f"Keychain item '{KEYCHAIN_SERVICE}' unavailable "
                      f"(security exit {result.returncode})")
    text = result.stdout.strip()
    return _decode_security_hex(text) or text


def _parse_keychain_account(text: str):
    # Attribute line looks like:     "acct"<blob>="alice"
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith('"acct"'):
            continue
        value = line.split("=", 1)[1].strip() if "=" in line else ""
        if value.startswith("0x"):      # non-printable account: fail closed
            return None
        value = value.strip('"')
        return value if value and value != "<NULL>" else None
    return None


def _keychain_account():
    try:
        result = _run_security(["find-generic-password", "-s", KEYCHAIN_SERVICE])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return _parse_keychain_account(result.stdout)


def _keychain_signature(raw: str):
    return ("keychain", hashlib.sha256(raw.encode()).hexdigest())


def _keychain_write(data: dict) -> str:
    """Update Claude Code's item in place (same account, `-U`), keeping every
    other key in the blob. Like Syrtis, the JSON briefly rides on argv; the item
    is already readable by this user while the Keychain is unlocked."""
    account = _keychain_account()
    if not account:
        raise OSError("Keychain account for the credential item is unresolved")
    payload = json.dumps(data, separators=(",", ":"))
    try:
        result = _run_security(["add-generic-password", "-U", "-s", KEYCHAIN_SERVICE,
                                "-a", account, "-w", payload])
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OSError(f"Keychain write failed ({type(error).__name__})") from None
    if result.returncode != 0:
        raise OSError(f"Keychain write failed (security exit {result.returncode})")
    return payload


def _credentials_signature():
    """File mode only; Keychain mode signs the content it reads."""
    info = CREDENTIALS_FILE.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("credentials path is not a regular file")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _read_credentials() -> dict:
    with open(CREDENTIALS_FILE, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("credentials JSON is not an object")
    return data


def _read_credentials_with_signature():
    if CREDENTIALS_SOURCE == "keychain":
        raw = _keychain_read_raw()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("credentials JSON is not an object")
        return data, _keychain_signature(raw)
    before = _credentials_signature()
    data = _read_credentials()
    after = _credentials_signature()
    if before != after:
        raise OSError("credentials changed while being read")
    return data, after


def _write_credentials(data: dict) -> None:
    if CREDENTIALS_SOURCE == "keychain":
        # Claude Code may have rotated the item since we read it; never clobber
        # a newer token with ours (security(1) has no compare-and-swap).
        _, current = _read_credentials_with_signature()
        if current != _oauth_cache.get("signature"):
            raise OSError("Keychain item changed since it was read — not overwriting")
        _oauth_cache["signature"] = _keychain_signature(_keychain_write(data))
        return
    tmp = CREDENTIALS_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.chmod(tmp, 0o600)
    tmp.replace(CREDENTIALS_FILE)
    _oauth_cache["signature"] = _credentials_signature()


def _oauth_from(data):
    return data.get("claudeAiOauth") or data.get("oauth") or {}


def _validate_oauth(oauth):
    if not isinstance(oauth, dict):
        raise ValueError("OAuth credentials are not an object")
    token = oauth.get("accessToken")
    if not isinstance(token, str) or not token:
        raise ValueError("credentials contain no access token")
    expires = oauth.get("expiresAt")
    if expires is not None and (
            isinstance(expires, bool) or not isinstance(expires, (int, float))):
        raise ValueError("credentials contain an invalid expiry")
    refresh = oauth.get("refreshToken")
    if refresh is not None and (not isinstance(refresh, str) or not refresh):
        raise ValueError("credentials contain an invalid refresh token")
    return oauth


def _expires_at(oauth):
    value = oauth.get("expiresAt", 0)
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def reload_credentials_if_changed() -> bool:
    """Accept an externally replaced token and clear both backoff domains.

    A temporary missing/partial/invalid file leaves the in-memory credentials
    untouched and the old signature in place, so the next poll retries it.
    """
    if STATIC_TOKEN:
        return False
    prefetched = None
    try:
        if CREDENTIALS_SOURCE == "keychain":
            # One `security` call per poll: the content hash is the signature.
            prefetched = _read_credentials_with_signature()
            signature = prefetched[1]
        else:
            signature = _credentials_signature()
    except (OSError, ValueError):
        return False
    with _cred_lock:
        if signature == _oauth_cache.get("signature"):
            return False
        try:
            incoming, verified_signature = prefetched or _read_credentials_with_signature()
            incoming_oauth = _validate_oauth(_oauth_from(incoming))
        except (OSError, ValueError, json.JSONDecodeError):
            return False

        current = _oauth_from(_oauth_cache.get("data") or {})
        current = current if isinstance(current, dict) else {}
        accepted = (not current
                    or incoming_oauth.get("accessToken") != current.get("accessToken")
                    or _expires_at(incoming_oauth) > _expires_at(current))
        if accepted:
            _oauth_cache["data"] = incoming
            _oauth_cache["refresh_after"] = 0.0
        _oauth_cache["signature"] = verified_signature

    if accepted:
        with _cache_lock:
            _cache["retry_after"] = 0.0
            _cache["ts"] = 0.0
        log("[creds] external credential update accepted")
        _refresh_wakeup.set()
    return accepted


def _refresh_access_token(oauth: dict) -> dict:
    """Exchange the refresh token for a new access token."""
    body = urlencode({
        "grant_type": "refresh_token",
        "refresh_token": oauth["refreshToken"],
        "client_id": CLIENT_ID,
    }).encode()
    req = urllib.request.Request(
        REFRESH_URL, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode())
    oauth["accessToken"] = payload["access_token"]
    if payload.get("refresh_token"):
        oauth["refreshToken"] = payload["refresh_token"]
    oauth["expiresAt"] = int(time.time() * 1000) + \
        int(payload.get("expires_in", 3600)) * 1000
    log("[oauth] access token refreshed")
    return oauth


def get_access_token(force_refresh: bool = False) -> str:
    if STATIC_TOKEN:
        return STATIC_TOKEN
    with _cred_lock:
        # Use the in-memory copy once loaded; only read the file on first use.
        # This keeps a refreshed token even if persisting it to disk fails,
        # so a write error can't cause a refresh on every single request.
        if _oauth_cache["data"] is None:
            data, signature = _read_credentials_with_signature()
            _oauth_cache["signature"] = signature
        else:
            data = _oauth_cache["data"]
        try:
            oauth = _validate_oauth(_oauth_from(data))
        except ValueError as error:
            raise RuntimeError(
                f"no accessToken in {_credentials_label()} — log in with "
                "'claude /login' on this machine or copy the file here") from error
        now      = time.time()
        now_ms   = int(now * 1000)
        exp      = _expires_at(oauth)
        unusable = exp <= now_ms + 60_000                       # token gone / about to be
        # Keychain mode shares the item with Claude Code, which keeps it fresh:
        # refresh only when it is actually expiring, so the two clients don't
        # rotate one refresh token out from under each other (Syrtis does the same).
        lead_ms  = 60_000 if CREDENTIALS_SOURCE == "keychain" else REFRESH_LEAD * 1000
        due      = force_refresh or exp <= now_ms + lead_ms
        # After a refresh 429 we must not retry every fetch (that keeps the refresh
        # endpoint's rolling rate limit alive) — honor a backoff. But if the token
        # is actually unusable we have no choice but to try regardless.
        if due and (unusable or now >= _oauth_cache["refresh_after"]):
            try:
                oauth = _refresh_access_token(oauth)
                data["claudeAiOauth"] = oauth
                _oauth_cache["refresh_after"] = 0.0
                try:
                    _write_credentials(data)   # best-effort; memory copy is authoritative
                except OSError as ex:
                    log(f"[oauth] warning: could not persist refreshed token ({ex}) "
                        "— keeping it in memory")
            except Exception as ex:                             # noqa: BLE001
                if unusable:
                    raise   # no valid token left to fall back on
                _oauth_cache["refresh_after"] = now + REFRESH_BACKOFF
                log(f"[oauth] early refresh failed ({ex}); token still valid "
                    f"~{int((exp - now_ms) / 60000)} min — next attempt in "
                    f"{int(REFRESH_BACKOFF / 60)} min")
        _oauth_cache["data"] = data
        return oauth["accessToken"]


def install_credentials(supplied: dict) -> dict:
    """Replace the stored credentials with a freshly-supplied blob (from a
    browser `claude auth login` on another machine).

    Anthropic rate-limits the refresh-token grant hard for third-party clients,
    so auto-refresh can stay stuck at 429 for a long time. This lets you push a
    fresh access token (obtained via the browser login, a *different* grant that
    isn't limited) straight in: it writes the credentials file AND updates the
    in-memory cache, so it takes effect on the next fetch — no restart, and
    without touching the refresh endpoint. Returns a token-free summary.
    """
    oauth = supplied.get("claudeAiOauth") or supplied.get("oauth")
    if oauth is None and supplied.get("accessToken"):
        oauth = supplied                      # bare oauth object — wrap it
        supplied = {"claudeAiOauth": oauth}
    oauth = _validate_oauth(oauth)

    with _cred_lock:
        try:
            _write_credentials(supplied)
            persisted = True
        except OSError as ex:
            log(f"[creds] warning: could not persist to {CREDENTIALS_FILE} "
                f"({ex}) — keeping the new token in memory only")
            persisted = False
        _oauth_cache["data"] = supplied
        _oauth_cache["refresh_after"] = 0.0   # fresh token → allow refreshes again
    # Let the next /usage call fetch immediately with the new token.
    with _cache_lock:
        _cache["retry_after"] = 0.0
        _cache["ts"] = 0.0
    _refresh_wakeup.set()

    exp    = _expires_at(oauth)
    exp_in = max(0, int((exp - time.time() * 1000) / 60000)) if exp else 0
    log(f"[creds] new credentials installed — expires in ~{exp_in} min, "
        f"persisted: {persisted}")
    return {"ok": True, "persisted": persisted, "expiresInMin": exp_in,
            "keys": sorted(oauth.keys())}

# ── Upstream fetch + normalization ───────────────────────────────────

def _fetch_upstream(token: str) -> dict:
    req = urllib.request.Request(USAGE_URL, headers={
        "Authorization": f"Bearer {token}",
        "anthropic-beta": BETA_HEADER,
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def _iso_from_any(value) -> str:
    """Accept ISO strings or epoch seconds/millis, return ISO 8601 UTC."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:          # milliseconds
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
    return ""


def _pct_from_any(value) -> int:
    # The OAuth usage endpoint returns utilization as a percentage on a 0-100
    # scale (e.g. 6.0 = 6%), so 1.0 means 1%. Do NOT treat 0 < v <= 1 as a
    # fraction to scale by 100 — that turned a real 1% into 100%.
    if value is None:
        return 0
    return max(0, min(100, round(float(value))))


def _pick(d: dict, *keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _norm_block(block) -> dict:
    if not isinstance(block, dict):
        return {"available": False, "utilization": 0, "resetsAt": ""}
    util = _pick(block, "utilization", "utilization_pct", "used_pct", "percent")
    rst  = _pick(block, "resets_at", "reset_at", "resetsAt", "resets", "reset_time")
    return {
        "available": util is not None,
        "utilization": _pct_from_any(util),
        "resetsAt": _iso_from_any(rst),
    }


def normalize(raw: dict) -> dict:
    five = _pick(raw, "five_hour", "fiveHour", "session")
    week = _pick(raw, "seven_day", "sevenDay", "weekly")
    opus = _pick(raw, "seven_day_opus", "sevenDayOpus", "weekly_opus", "seven_day_sonnet_opus")
    out = {
        "valid": True,
        "model": str(_pick(raw, "model", "current_model") or ""),
        "fiveHour": _norm_block(five),
        "sevenDay": _norm_block(week),
        "sevenDayOpus": _norm_block(opus),
        "fetchedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return out

# ── Cache ────────────────────────────────────────────────────────────

_cache_lock = threading.Lock()
_cache: dict = {"body": None, "raw": None, "ts": 0.0, "stale": False,
                "retry_after": 0.0, "last_error": None}


def _stale() -> dict:
    """A copy of the cached body flagged as stale."""
    body = dict(_cache["body"])
    body["stale"] = True
    return body


def _ratelimit_headers(e: "urllib.error.HTTPError") -> dict:
    """The Retry-After / anthropic-ratelimit-* headers from a response, for logging."""
    if not e.headers:
        return {}
    return {k: v for k, v in e.headers.items()
            if "ratelimit" in k.lower() or k.lower() == "retry-after"}


def _retry_after_seconds(e: "urllib.error.HTTPError") -> float:
    """How long to back off: prefer Retry-After, else the latest
    anthropic-ratelimit-*-reset timestamp, else BACKOFF_429. Clamped to BACKOFF_MAX."""
    now = datetime.now(timezone.utc)
    hdrs = e.headers if e.headers else {}

    ra = hdrs.get("Retry-After")
    if ra:
        ra = ra.strip()
        if ra.isdigit():
            return min(float(ra), BACKOFF_MAX)
        try:
            return max(0.0, min((parsedate_to_datetime(ra) - now).total_seconds(), BACKOFF_MAX))
        except (TypeError, ValueError):
            pass

    # Anthropic returns reset timestamps per limited dimension — wait for the latest.
    latest = 0.0
    for k, v in (hdrs.items() if hdrs else []):
        if k.lower().startswith("anthropic-ratelimit") and k.lower().endswith("-reset"):
            try:
                when = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                latest = max(latest, (when - now).total_seconds())
            except ValueError:
                pass
    if latest > 0:
        return min(latest, BACKOFF_MAX)

    return float(BACKOFF_429)


def get_usage(force: bool = False) -> dict:
    now = time.time()
    with _cache_lock:
        # In a rate-limit cooldown, never touch upstream (even on force) until the
        # backoff expires — otherwise repeated polls keep hitting 429 and hold the
        # cooldown open. Serve stale if we have any; if not (cold start during a
        # rate limit), surface an error but STILL don't poll upstream.
        if now < _cache["retry_after"]:
            if _cache["body"]:
                return _stale()
            raise RuntimeError(
                f"rate limited — retrying upstream in {int(_cache['retry_after'] - now)}s")

        # Serve cache unless it's older than the window — or, for a forced
        # refresh, older than the (much smaller) force floor.
        if _cache["body"]:
            window = FORCE_MIN_SECONDS if force else CACHE_SECONDS
            if now - _cache["ts"] < window:
                return _cache["body"]

    # Network I/O is outside _cache_lock.  Single-flight is enforced by
    # request_refresh(), while HTTP readers remain free to return last-good.
    try:
        token = get_access_token()
        try:
            raw = _fetch_upstream(token)
        except urllib.error.HTTPError as e:
            if e.code == 401 and not STATIC_TOKEN:
                log("[upstream] 401 — forcing token refresh")
                token = get_access_token(force_refresh=True)
                raw = _fetch_upstream(token)
            else:
                raise
        body = normalize(raw)
        observed_at = time.time()
        with _cache_lock:
            _cache.update(body=body, raw=raw, ts=now, fetched_ts=observed_at,
                          stale=False, retry_after=0.0, last_error=None)
        if _merger.accept_body(body, observed_at, "oauth", now=observed_at):
            _schedule_snapshot()
        log(f"[upstream] ok — 5h {body['fiveHour']['utilization']}% / "
            f"7d {body['sevenDay']['utilization']}%")
        return body

    except urllib.error.HTTPError as e:
        with _cache_lock:
            _cache["ts"] = now
            _cache["stale"] = True
            _cache["last_error"] = {"category": "http", "status": e.code}
            if e.code == 429:
                url = getattr(e, "url", "") or ""
                # Refresh-endpoint limits are slow to clear — back off hard there.
                wait = REFRESH_BACKOFF if "oauth/token" in url else _retry_after_seconds(e)
                _cache["retry_after"] = now + wait
                log(f"[upstream] HTTP 429 from {url or '?'} — "
                    f"backing off {int(wait)}s; "
                    f"rate-limit headers: {_ratelimit_headers(e) or 'none'}")
            else:
                log(f"[upstream] HTTP {e.code}: {e.reason}")
            if _cache["body"]:
                return _stale()
        raise
    except Exception as e:                      # noqa: BLE001
        log(f"[upstream] error: {e}")
        with _cache_lock:
            _cache["last_error"] = (
                {"category": "network"}
                if isinstance(e, (TimeoutError, urllib.error.URLError))
                else {"category": "credentials"})
            if _cache["body"]:
                # Same back-off as the HTTPError path: push the next attempt
                # out a full cache window so a sustained outage (DNS/network
                # down) can't make every client request hit upstream.
                _cache["ts"] = now
                _cache["stale"] = True
                return _stale()
        raise


def _safe_refresh_error(error):
    """Return an observable error category without leaking upstream content."""
    if isinstance(error, urllib.error.HTTPError):
        return {"category": "http", "status": error.code}
    if isinstance(error, (TimeoutError, urllib.error.URLError)):
        return {"category": "network"}
    if isinstance(error, (OSError, ValueError, json.JSONDecodeError)):
        return {"category": "credentials"}
    return {"category": "internal"}


def _run_refresh():
    global _refresh_inflight
    try:
        get_usage(force=True)
        with _refresh_condition:
            if _cache.get("stale"):
                _refresh_state["state"] = (
                    "backoff" if _cache.get("retry_after", 0) > time.time() else "error")
                _refresh_state["last_error"] = _cache.get("last_error") or {"category": "upstream"}
            else:
                _refresh_state["state"] = "ready"
                _refresh_state["last_success_at"] = time.time()
                _refresh_state["last_error"] = None
    except Exception as error:  # noqa: BLE001
        with _refresh_condition:
            _refresh_state["state"] = "backoff" if _cache.get("retry_after", 0) > time.time() else "error"
            _refresh_state["last_error"] = _safe_refresh_error(error)
    finally:
        with _refresh_condition:
            _refresh_state["last_refresh_at"] = time.time()
            _refresh_inflight = False
            _refresh_condition.notify_all()


def request_refresh(wait_seconds=0.0, force=False):
    """Join or start the one allowed OAuth refresh.

    Returns True only when a new request was started.  Callers may wait for the
    shared request, but an HTTP handler never waits longer than its supplied
    deadline and can always fall back to the merger's last-good state.
    """
    global _refresh_inflight, _last_fetch_started
    credentials_changed = reload_credentials_if_changed()
    now = time.time()
    started = False
    with _refresh_condition:
        if not _refresh_inflight:
            retry_after = _cache.get("retry_after", 0.0)
            min_elapsed = now - _last_fetch_started >= MIN_FETCH_SECONDS
            if (credentials_changed or (now >= retry_after and min_elapsed)):
                _refresh_inflight = True
                _last_fetch_started = now
                _refresh_state["state"] = "refreshing"
                started = True
                worker = threading.Thread(target=_run_refresh, name="usage-refresh", daemon=True)
                worker.start()
        if wait_seconds > 0 and _refresh_inflight:
            deadline = time.monotonic() + wait_seconds
            while _refresh_inflight:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                _refresh_condition.wait(remaining)
    return started


def _background_refresh_loop():
    # Small startup jitter prevents a fleet of restarted services from aligning.
    _refresh_wakeup.wait(random.uniform(0, 5))
    while not _refresh_stop.is_set():
        request_refresh()
        delay = POLL_SECONDS + random.uniform(0, 5)
        _refresh_wakeup.clear()
        _refresh_wakeup.wait(delay)


def start_background_poller():
    global _refresh_thread
    if _refresh_thread and _refresh_thread.is_alive():
        return
    _refresh_stop.clear()
    _refresh_thread = threading.Thread(
        target=_background_refresh_loop, name="usage-poller", daemon=True)
    _refresh_thread.start()


def stop_background_poller(timeout=2):
    _refresh_stop.set()
    _refresh_wakeup.set()
    if _refresh_thread:
        _refresh_thread.join(timeout=timeout)


def restore_snapshot():
    global _snapshot_loaded
    try:
        document = _snapshot_store.load()
        _snapshot_loaded = bool(document and _merger.restore(document))
        if _snapshot_loaded:
            log("[snapshot] restored last-good usage")
    except (OSError, ValueError) as error:
        _snapshot_loaded = False
        log(f"[snapshot] ignored unsafe or invalid snapshot ({type(error).__name__})")
    return _snapshot_loaded

# ── Claude Code account usage ───────────────────────────────────────

_PUSH_WINDOWS = ("fiveHour", "sevenDay")
_pushed_usage = {}
_pushed_lock = threading.Lock()


def _record_pushed_usage(limits, now):
    if not isinstance(limits, dict):
        return
    observed = limits.get("observedAt")
    if type(observed) not in (int, float) or not 0 < observed <= now + 60:
        return
    observed = min(observed, now)
    changed = False
    with _pushed_lock:
        for key in _PUSH_WINDOWS:
            block = limits.get(key)
            if not isinstance(block, dict):
                continue
            used = block.get("usedPercentage")
            if type(used) not in (int, float) or not 0 <= used <= 100:
                continue
            previous = _pushed_usage.get(key)
            if previous and observed <= previous[0]:
                continue
            reset = block.get("resetsAt")
            reset = reset if type(reset) in (int, float) and 0 < reset < 253402300800 else None
            if reset is not None and reset <= observed:
                continue
            _pushed_usage[key] = (observed, reset, {
                "available": True, "utilization": _pct_from_any(used),
                "resetsAt": _iso_from_any(reset),
            })
            changed |= _merger.accept(key, used, reset, observed, "statusline", now=now)
    if changed:
        with _refresh_condition:
            _refresh_state["state"] = "ready"
        _schedule_snapshot()


def _epoch(stamp):
    try:
        dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return dt.timestamp() if dt.tzinfo else None
    except (AttributeError, ValueError, OverflowError, OSError):
        return None


def get_dashboard_usage(force=False):
    # Import an old in-memory OAuth cache into the merger.  This also makes a
    # rolling upgrade preserve observations fetched before the new runtime was
    # initialized.
    with _cache_lock:
        upstream = _cache["body"]
        attempted_at = _cache["ts"]
        retry_after = _cache["retry_after"]
        fetched_at = _cache.get("fetched_ts")
    if upstream:
        observed = fetched_at or _epoch(upstream.get("fetchedAt")) or attempted_at
        _merger.accept_body(upstream, observed, "oauth")

    if force:
        request_refresh(wait_seconds=REFRESH_WAIT_SECONDS, force=True)

    now = time.time()
    body = _merger.response(now=now, stale_seconds=STALE_SECONDS)
    if upstream:
        body["model"] = str(upstream.get("model") or "")
    if not _merger.has_observations():
        _refresh_wakeup.set()
        raise RuntimeError("no usage observations available")
    if body["stale"]:
        _refresh_wakeup.set()

    with _refresh_condition:
        timed_out = force and _refresh_inflight
        refresh_state = _refresh_state["state"]
        last_refresh_at = _refresh_state["last_refresh_at"]
        last_error = _refresh_state["last_error"]
    if timed_out:
        body["stale"] = True
        for key in ("fiveHour", "sevenDay", "sevenDayOpus"):
            if body[key]["available"]:
                body[key]["stale"] = True
    body["nextRefreshSec"] = max(
        0, round(max(_last_fetch_started + MIN_FETCH_SECONDS, retry_after) - now))
    body["refreshState"] = refresh_state
    body["lastRefreshAt"] = last_refresh_at or None
    body["lastRefreshError"] = last_error
    return body


# ── Claude Code status (fed by sanitized hooks) ─────────────────────

_status = StatusStore(ACTIVITY_TTL, TERMINAL_TTL)


def current_activity() -> str:
    """Compatibility field retained in /usage and /health."""
    return _status.activity()


def _credential_state():
    if STATIC_TOKEN:
        return "static"
    with _cred_lock:
        oauth = _oauth_from(_oauth_cache.get("data") or {})
        oauth = oauth if isinstance(oauth, dict) else {}
        expires_at = _expires_at(oauth)
    if isinstance(oauth.get("accessToken"), str) and oauth.get("accessToken"):
        return "expired" if expires_at and expires_at <= int(time.time() * 1000) else "ready"
    if CREDENTIALS_SOURCE == "keychain":
        return "available"   # existence is only known by reading (one prompt-able call)
    return "available" if CREDENTIALS_FILE.exists() else "missing"


def _health_payload():
    now = time.time()
    with _refresh_condition:
        last_success = _refresh_state["last_success_at"]
    with _cache_lock:
        cache_ts = _cache["ts"]
        retry_after = _cache["retry_after"]
    return {
        "ok": True,
        "version": PROXY_VERSION,
        "cacheAge": round(now - cache_ts) if cache_ts else None,
        "activity": current_activity(),
        "snapshotLoaded": _snapshot_loaded,
        "credentialState": _credential_state(),
        "lastSuccessAgeSec": round(now - last_success) if last_success else None,
        "retryInSec": max(0, round(retry_after - now)),
    }

# ── HTTP server ──────────────────────────────────────────────────────

def _is_private(addr: str) -> bool:
    try:
        ip = ip_address(addr)
        return ip.is_private or ip.is_loopback
    except ValueError:
        return False


def _is_loopback(addr: str) -> bool:
    try:
        return ip_address(addr).is_loopback
    except ValueError:
        return False


class Handler(BaseHTTPRequestHandler):
    server_version = f"claude-usage-proxy/{PROXY_VERSION}"

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _effective_client_ip(self) -> str:
        """Real client IP, honoring X-Forwarded-For ONLY when the direct peer
        is loopback. Tailscale Funnel/Serve terminates TLS locally and reverse-
        proxies to us, so every Funnel request arrives from 127.0.0.1 with the
        real (often public) client in X-Forwarded-For — without this, the
        no-token fallback below would treat all Funnel traffic as local.
        We trust XFF only from a loopback peer, so a direct attacker on a
        0.0.0.0 bind cannot spoof a private address (their peer isn't loopback).
        """
        peer = self.client_address[0]
        if _is_loopback(peer):
            xff = self.headers.get("X-Forwarded-For", "")
            if xff:
                return xff.split(",")[0].strip()
        return peer

    def _authorized(self) -> bool:
        if AUTH_TOKEN:
            hdr = self.headers.get("Authorization", "")
            # Constant-time compare so the token can't be recovered by timing.
            return hmac.compare_digest(hdr, f"Bearer {AUTH_TOKEN}")
        # No token configured → private/loopback clients only. Funnel-forwarded
        # public requests are rejected here because _effective_client_ip()
        # surfaces the real X-Forwarded-For client, not the loopback proxy hop.
        return _is_private(self._effective_client_ip())

    def do_GET(self) -> None:                       # noqa: N802
        route = self.path.split("?")[0]
        if route == "/health":
            self._send(200, _health_payload())
            return
        if route == "/status":
            if not self._authorized():
                self._send(401, {"error": "unauthorized"})
                return
            self._send(200, _status.snapshot())
            return
        if route != "/usage":
            self._send(404, {"error": "not found"})
            return
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
            return
        query = parse_qs(urlsplit(self.path).query)
        force = (query.get("force") or [""])[0].lower() in ("1", "true")
        try:
            body = get_dashboard_usage(force=force)
            body["activity"] = current_activity()   # live — never part of the usage cache
            self._send(200, body)
        except Exception as e:                      # noqa: BLE001
            self._send(502, {"valid": False, "error": str(e)})

    def _post_state(self) -> None:
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
            return
        legacy_event = (parse_qs(urlsplit(self.path).query).get("event") or [""])[0]
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length > 65536:
            self._send(400, {"error": "oversized body"})
            return
        payload = {}
        if length > 0:
            try:
                payload = json.loads(self.rfile.read(length).decode())
            except (ValueError, UnicodeDecodeError):
                self._send(400, {"error": "invalid JSON"})
                return
        try:
            status = _status.record(payload, legacy_event=legacy_event)
        except ValueError as ex:
            self._send(400, {"error": str(ex)})
            return
        if payload.get("event") == "metrics" and not legacy_event:
            _record_pushed_usage(payload.get("rateLimits"), time.time())
        self._send(200, {"ok": True, "activity": current_activity(), "status": status})

    def do_POST(self) -> None:                      # noqa: N802
        route = self.path.split("?")[0]
        if route == "/state":
            self._post_state()
            return
        if route != "/credentials":
            self._send(404, {"error": "not found"})
            return
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
            return
        if STATIC_TOKEN:
            self._send(409, {"error": "proxy runs in STATIC_ACCESS_TOKEN mode; "
                                      "credential upload is disabled"})
            return
        if CREDENTIALS_SOURCE == "keychain":
            # The pushed token would come from this same Keychain item; writing
            # a remote upload into Claude Code's item is not worth the risk.
            self._send(409, {"error": "proxy reads Claude Code's Keychain item directly; "
                                      "run `claude` to refresh it instead"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 65536:
            self._send(400, {"error": "missing or oversized body"})
            return
        try:
            supplied = json.loads(self.rfile.read(length).decode())
        except (ValueError, UnicodeDecodeError) as e:
            self._send(400, {"error": f"invalid JSON: {e}"})
            return
        try:
            self._send(200, install_credentials(supplied))
        except ValueError as e:                     # malformed credentials
            self._send(400, {"error": str(e)})
        except Exception as e:                      # noqa: BLE001
            self._send(500, {"error": str(e)})

    def log_message(self, fmt, *args):              # quiet default access log
        pass


def _user_agent_from_version(stdout: str):
    parts = (stdout or "").split()
    return f"claude-code/{parts[0]}" if parts else None


def detect_user_agent() -> str:
    """Mirror the installed Claude Code version, as Syrtis does. launchd's PATH
    is minimal, so also look in the usual install locations."""
    if os.environ.get("USER_AGENT", "").strip():
        return USER_AGENT
    search = os.pathsep.join([os.environ.get("PATH", ""),
                              str(Path.home() / ".local" / "bin"),
                              str(Path.home() / ".claude" / "local"),
                              "/opt/homebrew/bin", "/usr/local/bin"])
    binary = shutil.which("claude", path=search)
    if not binary:
        return USER_AGENT_FALLBACK
    try:
        result = subprocess.run([binary, "--version"], capture_output=True,
                                text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return USER_AGENT_FALLBACK
    detected = result.returncode == 0 and _user_agent_from_version(result.stdout)
    return detected or USER_AGENT_FALLBACK


def main() -> int:
    global _snapshot_writer, USER_AGENT
    USER_AGENT = detect_user_agent()
    if not STATIC_TOKEN and CREDENTIALS_SOURCE == "file" and not CREDENTIALS_FILE.exists():
        log(f"[warn] {CREDENTIALS_FILE} not found and STATIC_ACCESS_TOKEN unset — "
            "serving snapshot if available and watching for credentials")
    if not AUTH_TOKEN:
        log("[warn] AUTH_TOKEN not set — /usage restricted to private/loopback "
            "clients (Funnel-forwarded public requests are rejected via "
            "X-Forwarded-For). Set AUTH_TOKEN anyway before exposing via "
            "Tailscale Funnel — it is the only real access control.")
    _snapshot_writer = SnapshotWriter(
        _merger, _snapshot_store,
        on_error=lambda error: log(
            f"[snapshot] write failed ({type(error).__name__})"),
    )
    restore_snapshot()
    start_background_poller()
    log(f"[start] claude-usage-proxy v{PROXY_VERSION} — listening on {BIND}:{PORT}, "
        f"poll {POLL_SECONDS}s / minimum fetch {MIN_FETCH_SECONDS}s, "
        f"credentials: {'static token' if STATIC_TOKEN else _credentials_label()}, "
        f"user-agent {USER_AGENT}")
    try:
        ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
    finally:
        stop_background_poller()
    return 0


if __name__ == "__main__":
    sys.exit(main())
