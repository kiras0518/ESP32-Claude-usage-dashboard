import json
import subprocess
import time
import unittest
from unittest import mock

import claude_usage_proxy as proxy


def _blob(token, expires_ms, refresh="refresh-1"):
    return json.dumps({
        "claudeAiOauth": {"accessToken": token, "refreshToken": refresh,
                          "expiresAt": expires_ms},
        "mcpOAuth": {"keep": "me"},
    })


class FakeSecurity:
    """Stands in for /usr/bin/security; tests never reach the real Keychain."""

    def __init__(self, value, account="alice"):
        self.value = value
        self.account = account
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[0] == "find-generic-password" and args[-1] == "-w":
            return subprocess.CompletedProcess(args, 0, self.value + "\n", "")
        if args[0] == "find-generic-password":
            out = f'keychain: "login.keychain-db"\n    "acct"<blob>="{self.account}"\n'
            return subprocess.CompletedProcess(args, 0, out, "")
        if args[0] == "add-generic-password":
            self.value = args[args.index("-w") + 1]
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected security call {args}")


class KeychainCredentialTests(unittest.TestCase):
    def setUp(self):
        self.saved = (proxy.CREDENTIALS_SOURCE, proxy.STATIC_TOKEN,
                      proxy._oauth_cache, proxy._cache)
        proxy.CREDENTIALS_SOURCE = "keychain"
        proxy.STATIC_TOKEN = ""
        proxy._oauth_cache = {"data": None, "refresh_after": 0.0, "signature": None}
        proxy._cache = {"body": None, "ts": 99.0, "retry_after": 9999999999.0,
                        "stale": True, "last_error": None}
        self.future = int(time.time() * 1000) + 3600 * 1000   # 1 h left

    def tearDown(self):
        (proxy.CREDENTIALS_SOURCE, proxy.STATIC_TOKEN,
         proxy._oauth_cache, proxy._cache) = self.saved

    def test_source_resolution(self):
        self.assertEqual("keychain", proxy._resolve_credentials_source("auto", "darwin"))
        self.assertEqual("file", proxy._resolve_credentials_source("auto", "linux"))
        self.assertEqual("file", proxy._resolve_credentials_source("FILE", "darwin"))
        self.assertEqual("keychain", proxy._resolve_credentials_source("keychain", "linux"))
        self.assertEqual("keychain", proxy._resolve_credentials_source("bogus", "darwin"))

    def test_hex_rendering_is_decoded_only_when_non_printable(self):
        self.assertEqual("café", proxy._decode_security_hex("café".encode().hex()))
        self.assertIsNone(proxy._decode_security_hex("abcd"))          # printable bytes
        self.assertIsNone(proxy._decode_security_hex('{"a":1}'))

    def test_account_parsing_fails_closed_on_hex_account(self):
        self.assertEqual("alice", proxy._parse_keychain_account('    "acct"<blob>="alice"'))
        self.assertIsNone(proxy._parse_keychain_account('    "acct"<blob>=0x00FF  "ab"'))
        self.assertIsNone(proxy._parse_keychain_account('    "acct"<blob>=<NULL>'))

    def test_claude_code_rotation_is_picked_up_and_clears_backoffs(self):
        fake = FakeSecurity(_blob("old", self.future))
        with mock.patch.object(proxy, "_run_security", fake):
            self.assertEqual("old", proxy.get_access_token())
            self.assertFalse(proxy.reload_credentials_if_changed())   # unchanged item
            fake.value = _blob("new", self.future + 1000)
            self.assertTrue(proxy.reload_credentials_if_changed())
            self.assertEqual("new", proxy.get_access_token())
        self.assertEqual(0.0, proxy._cache["retry_after"])
        self.assertEqual(0.0, proxy._oauth_cache["refresh_after"])

    def test_no_early_refresh_while_token_still_valid(self):
        fake = FakeSecurity(_blob("valid", self.future))
        with mock.patch.object(proxy, "_run_security", fake), \
             mock.patch.object(proxy, "REFRESH_LEAD", 7200), \
             mock.patch.object(proxy, "_refresh_access_token",
                               side_effect=AssertionError("must not refresh")):
            self.assertEqual("valid", proxy.get_access_token())
        self.assertFalse(any(c[0] == "add-generic-password" for c in fake.calls))

    def test_expired_token_refresh_writes_back_same_item_keeping_other_keys(self):
        fake = FakeSecurity(_blob("expired", int(time.time() * 1000) - 1000))

        def refreshed(oauth):
            oauth.update(accessToken="fresh", refreshToken="refresh-2",
                         expiresAt=self.future)
            return oauth

        with mock.patch.object(proxy, "_run_security", fake), \
             mock.patch.object(proxy, "_refresh_access_token", side_effect=refreshed):
            self.assertEqual("fresh", proxy.get_access_token())
            write = [c for c in fake.calls if c[0] == "add-generic-password"]
            self.assertEqual(1, len(write))
            self.assertIn("-U", write[0])
            self.assertEqual("alice", write[0][write[0].index("-a") + 1])
            stored = json.loads(fake.value)
            self.assertEqual("refresh-2", stored["claudeAiOauth"]["refreshToken"])
            self.assertEqual({"keep": "me"}, stored["mcpOAuth"])
            # Our own write must not look like an external change.
            self.assertFalse(proxy.reload_credentials_if_changed())

    def test_write_back_refuses_when_claude_code_changed_item_meanwhile(self):
        fake = FakeSecurity(_blob("expired", int(time.time() * 1000) - 1000))

        def refreshed(oauth):
            fake.value = _blob("claude-code-rotated", self.future)   # concurrent rotation
            oauth.update(accessToken="ours", expiresAt=self.future)
            return oauth

        with mock.patch.object(proxy, "_run_security", fake), \
             mock.patch.object(proxy, "_refresh_access_token", side_effect=refreshed):
            self.assertEqual("ours", proxy.get_access_token())   # kept in memory
        self.assertFalse(any(c[0] == "add-generic-password" for c in fake.calls))
        self.assertEqual("claude-code-rotated",
                         json.loads(fake.value)["claudeAiOauth"]["accessToken"])

    def test_missing_item_surfaces_without_crashing_reload(self):
        def missing(args):
            return subprocess.CompletedProcess(args, 44, "", "not found")

        with mock.patch.object(proxy, "_run_security", missing):
            self.assertFalse(proxy.reload_credentials_if_changed())
            with self.assertRaises(OSError):
                proxy.get_access_token()


class UserAgentTests(unittest.TestCase):
    def test_version_output_becomes_claude_code_user_agent(self):
        self.assertEqual("claude-code/2.1.5",
                         proxy._user_agent_from_version("2.1.5 (Claude Code)\n"))
        self.assertIsNone(proxy._user_agent_from_version(" \n"))

    def test_missing_cli_falls_back(self):
        with mock.patch.dict(proxy.os.environ, {"USER_AGENT": ""}), \
             mock.patch.object(proxy.shutil, "which", return_value=None):
            self.assertEqual(proxy.USER_AGENT_FALLBACK, proxy.detect_user_agent())


if __name__ == "__main__":
    unittest.main()
