import unittest
from unittest.mock import patch

from engines.api import run_api_test


class FakeResponse:
    def __init__(self, status_code: int):
        self.status_code = status_code


class FakeAsyncClient:
    def __init__(self, *args, **kwargs):
        self.timeout = kwargs.get("timeout")

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def request(self, method, url, json=None):
        return FakeResponse(201)


class ApiEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_api_test_uses_expected_status_code_field(self):
        with patch("engines.api.httpx.AsyncClient", return_value=FakeAsyncClient()):
            status, logs = await run_api_test({
                "steps": [
                    {
                        "action": "api_request",
                        "method": "GET",
                        "url": "https://example.com",
                        "expected_status_code": 201,
                    }
                ]
            })

        self.assertEqual(status, "SUCCESS")
        self.assertTrue(any("PASSED" in entry for entry in logs))


if __name__ == "__main__":
    unittest.main()
