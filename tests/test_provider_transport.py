import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from app.agent.provider_errors import ProviderError
from app.agent.provider_http import MAX_RESPONSE, _NoRedirect, request_json

KEY = "TEST-VALID-SENTINEL"


class _Opener:
    def __init__(self, result):
        self.result = result
    def open(self, request, timeout):
        if isinstance(self.result, Exception):
            raise self.result
        return io.BytesIO(self.result)


class TransportTests(unittest.TestCase):
    def request(self, result, provider="openai"):
        with patch("app.agent.provider_http.build_opener", return_value=_Opener(result)):
            return request_json("https://api.openai.com/v1/responses", provider=provider,
                headers={"Authorization": f"Bearer {KEY}"}, payload={"model":"fake"}, timeout_s=1)

    def test_rejects_redirect_and_bounds_response(self):
        self.assertIsNone(_NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.example"))
        with self.assertRaises(ProviderError) as error:
            self.request(b"a" * (MAX_RESPONSE + 1))
        self.assertEqual(error.exception.code, "provider_protocol_error")

    def test_error_body_never_reaches_exception(self):
        body = json.dumps({"error":{"code":"invalid_api_key", "message":KEY}}).encode()
        with self.assertRaises(ProviderError) as error:
            self.request(HTTPError("https://api.openai.com/v1/responses", 401, "", {}, io.BytesIO(body)))
        self.assertEqual(error.exception.code, "credential_rejected")
        self.assertNotIn(KEY, str(error.exception))
        self.assertNotIn(KEY, repr(error.exception))

    def test_network_failure_is_fixed_message(self):
        with self.assertRaises(ProviderError) as error:
            self.request(URLError(KEY))
        self.assertEqual(error.exception.code, "provider_unavailable")
        self.assertNotIn(KEY, str(error.exception))

    def test_gemini_unknown_bad_request_does_not_claim_key_rejection(self):
        body = json.dumps({"error":{"status":"INVALID_ARGUMENT", "message":KEY}}).encode()
        with self.assertRaises(ProviderError) as error:
            self.request(HTTPError("https://generativelanguage.googleapis.com", 400, "", {}, io.BytesIO(body)), provider="gemini")
        self.assertEqual(error.exception.code, "configuration_rejected")


if __name__ == "__main__":
    unittest.main()
