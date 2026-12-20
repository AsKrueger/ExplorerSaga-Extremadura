import email.message
import io
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datafactory import sources  # noqa: E402


def http_error(code, retry_after=None):
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://example.org", code, "error", headers, io.BytesIO())


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class DecodeCsvTest(unittest.TestCase):
    def test_utf8_without_bom_keeps_accents(self):
        self.assertEqual(sources.decode_csv("Mérida;Cáceres".encode("utf-8")), "Mérida;Cáceres")

    def test_utf8_with_bom_drops_the_bom(self):
        self.assertEqual(sources.decode_csv(b"\xef\xbb\xbf" + "Mérida".encode("utf-8")), "Mérida")

    def test_latin1_falls_back(self):
        self.assertEqual(sources.decode_csv("Mérida;Plasencia".encode("latin-1")), "Mérida;Plasencia")

    def test_header_parses_after_bom(self):
        text = sources.decode_csv(b"\xef\xbb\xbfnombre,municipio\r\nParador,M\xc3\xa9rida\r\n")
        self.assertTrue(text.startswith("nombre"))


class RetryPolicyTest(unittest.TestCase):
    def test_client_errors_are_not_retried(self):
        self.assertFalse(sources._is_retryable(http_error(400)))
        self.assertFalse(sources._is_retryable(http_error(404)))

    def test_rate_limit_and_server_errors_are_retried(self):
        for code in (429, 500, 502, 503, 504):
            self.assertTrue(sources._is_retryable(http_error(code)), code)

    def test_network_errors_are_retried(self):
        self.assertTrue(sources._is_retryable(urllib.error.URLError("sin conexión")))
        self.assertTrue(sources._is_retryable(TimeoutError()))

    def test_wait_uses_retry_after_with_a_cap(self):
        self.assertEqual(sources._retry_wait(http_error(429, "7"), 0), 7)
        self.assertEqual(sources._retry_wait(http_error(429, "9999"), 0), sources.MAX_RETRY_WAIT)

    def test_wait_falls_back_to_linear_backoff(self):
        self.assertEqual(sources._retry_wait(http_error(503), 1), 30)
        self.assertEqual(sources._retry_wait(http_error(429, "mañana"), 0), 15)
        self.assertEqual(sources._retry_wait(urllib.error.URLError("x"), 2), 45)


class RequestTest(unittest.TestCase):
    def test_bad_request_fails_at_once(self):
        with mock.patch.object(sources.urllib.request, "urlopen", side_effect=http_error(400)) as urlopen, \
                mock.patch.object(sources.time, "sleep") as sleep:
            with self.assertRaises(urllib.error.HTTPError):
                sources._request("https://example.org")
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_rate_limit_is_retried_then_succeeds(self):
        responses = [http_error(429, "2"), FakeResponse(b"ok")]
        with mock.patch.object(sources.urllib.request, "urlopen", side_effect=responses), \
                mock.patch.object(sources.time, "sleep") as sleep, \
                mock.patch("builtins.print"):
            self.assertEqual(sources._request("https://example.org"), b"ok")
        sleep.assert_called_once_with(2)

    def test_gives_up_after_the_last_attempt(self):
        with mock.patch.object(sources.urllib.request, "urlopen", side_effect=http_error(503)) as urlopen, \
                mock.patch.object(sources.time, "sleep"), mock.patch("builtins.print"):
            with self.assertRaises(urllib.error.HTTPError):
                sources._request("https://example.org", retries=3)
        self.assertEqual(urlopen.call_count, 3)


if __name__ == "__main__":
    unittest.main()
