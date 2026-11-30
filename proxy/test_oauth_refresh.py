import json
import unittest
from unittest import mock
from urllib.parse import parse_qs

import claude_usage_proxy as proxy


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self):
        return self.payload


class OAuthRefreshTests(unittest.TestCase):
    def test_refresh_uses_claude_code_endpoint_and_form_body(self):
        captured = {}

        def fake_urlopen(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return FakeResponse({
                "access_token": "new-access-token",
                "refresh_token": "rotated-refresh-token",
                "expires_in": 3600,
            })

        oauth = {"refreshToken": "refresh token / with symbols"}
        with mock.patch.object(proxy.urllib.request, "urlopen", fake_urlopen):
            result = proxy._refresh_access_token(oauth)

        request = captured["request"]
        self.assertEqual(
            "https://platform.claude.com/v1/oauth/token", request.full_url)
        self.assertEqual(
            "application/x-www-form-urlencoded",
            request.get_header("Content-type"),
        )
        self.assertEqual(15, captured["timeout"])
        fields = parse_qs(request.data.decode())
        self.assertEqual(["refresh_token"], fields["grant_type"])
        self.assertEqual(["refresh token / with symbols"], fields["refresh_token"])
        self.assertEqual([proxy.CLIENT_ID], fields["client_id"])
        self.assertEqual("new-access-token", result["accessToken"])
        self.assertEqual("rotated-refresh-token", result["refreshToken"])
        self.assertIn("expiresAt", result)


if __name__ == "__main__":
    unittest.main()
