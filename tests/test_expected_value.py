"""Regression tests: the default HTTP 200 expectation must not leak into UI steps.

Every test goes through normalize_payload, because the bug lived in the gap
between the normalizer and the engines.
"""
import unittest
from unittest.mock import patch

import httpx

from app import normalize_payload
from engines.api import run_api_test
from engines.ui import run_playwright_test


class FakeLocator:
    """A locator holding the elements it matched: dicts of text/value/attributes."""

    def __init__(self, matches):
        self.matches = matches

    @property
    def first(self):
        return FakeLocator(self.matches[:1])

    def or_(self, other):
        return FakeLocator(self.matches + [m for m in other.matches if m not in self.matches])

    async def count(self):
        return len(self.matches)

    async def is_visible(self):
        return bool(self.matches)

    async def wait_for(self, state="visible", timeout=None):
        if not self.matches:
            raise AssertionError("no matching element")

    async def input_value(self):
        return self.matches[0]["value"]

    async def get_attribute(self, name):
        return self.matches[0].get(name)


class FakePage:
    ELEMENTS = {
        "#status": {"text": "LIVE"},
        "#name": {"text": "", "value": "bob"},
        "#link": {"text": "Docs", "href": "/docs"},
        "#row": {"text": "Row one"},
    }

    def locator(self, selector):
        return FakeLocator([self.ELEMENTS[selector]] if selector in self.ELEMENTS else [])

    def get_by_text(self, text, exact=False):
        # As in Playwright, an empty string matches every element.
        return FakeLocator([e for e in self.ELEMENTS.values() if str(text).lower() in e["text"].lower()])

    def get_by_role(self, role, name=None, exact=False):
        return FakeLocator([])

    async def wait_for_timeout(self, timeout):
        return None

    async def screenshot(self, **kwargs):
        return b""


class FakeContext:
    async def new_page(self):
        return FakePage()


class FakeBrowser:
    async def close(self):
        return None


class FakePlaywright:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None


async def fake_browser_context(*args):
    return FakeBrowser(), FakeContext()


async def fake_stealth(page):
    return None


def mock_http(status_code, body=""):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(status_code, text=body))
    return patch("httpx.AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))


def payload(step, test_type="ui"):
    return normalize_payload({"testCase": {"testType": test_type, "steps": [step]}, "config": {}})


class UiExpectedValueTests(unittest.IsolatedAsyncioTestCase):
    async def run_step(self, **step):
        with (
            patch("engines.ui.async_playwright", FakePlaywright),
            patch("engines.ui.create_browser_context", fake_browser_context),
            patch("engines.ui.apply_playwright_stealth", fake_stealth),
        ):
            status, logs, _ = await run_playwright_test(payload(step))
        return status, "\n".join(logs)

    async def assert_step(self, expected_status, expected_log, **step):
        status, log = await self.run_step(**step)
        self.assertEqual(status, expected_status, log)
        self.assertIn(expected_log, log)

    async def test_verify_text_uses_value(self):
        for action in ("verify_text", "assert_text", "assert"):
            with self.subTest(action=action):
                await self.assert_step("SUCCESS", "Verified 'LIVE'", action=action, value="LIVE")
                await self.assert_step("FAILED", "no matching element", action=action, value="DOWN")

    async def test_verify_text_falls_back_to_description_and_target(self):
        await self.assert_step("SUCCESS", "Verified 'LIVE'", action="verify_text", description="Check 'LIVE' shows")
        await self.assert_step("SUCCESS", "Verified 'LIVE'", action="verify_text", target="LIVE")

    async def test_verify_text_explicit_expected_value_wins(self):
        await self.assert_step("SUCCESS", "Verified 'LIVE'", action="verify_text", expectedValue="LIVE", value="DOWN")

    async def test_verify_text_without_text_does_not_match_everything(self):
        await self.assert_step("SUCCESS", "Verified '#status'", action="verify_text", selector="#status")
        await self.assert_step("FAILED", "no matching element", action="verify_text", selector="#missing")
        await self.assert_step("FAILED", "Text assertion needs", action="verify_text")

    async def test_text_absent_uses_value(self):
        for action in ("assert_text_absent", "verify_text_absent", "assert_not_text"):
            with self.subTest(action=action):
                await self.assert_step("FAILED", "'LIVE' is still visible", action=action, value="LIVE")
                await self.assert_step("SUCCESS", "'DOWN' is absent", action=action, value="DOWN")
        await self.assert_step("FAILED", "Text absence assertion needs", action="assert_text_absent")

    async def test_assert_value_uses_value(self):
        await self.assert_step("SUCCESS", "Verified field value", action="assert_value", selector="#name", value="bob")
        await self.assert_step(
            "FAILED", "Expected value 'eve', got 'bob'", action="assert_value", selector="#name", value="eve"
        )

    async def test_assert_attribute_uses_value(self):
        step = {"action": "assert_attribute", "selector": "#link", "target": "Docs", "attribute": "href"}
        await self.assert_step("SUCCESS", "Verified attribute", value="/docs", **step)
        await self.assert_step("FAILED", "Expected href='/other'", value="/other", **step)

    async def test_assert_count_uses_value(self):
        step = {"action": "assert_count", "target": "Row one"}
        await self.assert_step("SUCCESS", "Verified count is 1", value="1", **step)
        await self.assert_step("FAILED", "Expected count 2, got 1", value="2", **step)
        await self.assert_step("FAILED", "needs expected_count", **step)

    async def test_api_assert_defaults_to_200(self):
        step = {"action": "api_assert", "url": "https://api.example.com/health"}
        with mock_http(200):
            await self.assert_step("SUCCESS", "passed for HTTP 200", **step)
        with mock_http(500):
            await self.assert_step("FAILED", "expected 200, got 500", **step)

    async def test_api_assert_explicit_expectation(self):
        step = {"action": "api_assert", "url": "https://api.example.com/health"}
        with mock_http(404):
            await self.assert_step("SUCCESS", "passed for HTTP 404", expectedValue=404, **step)
        with mock_http(200, body="all healthy"):
            await self.assert_step("SUCCESS", "passed for text 'healthy'", expectedValue="healthy", **step)


class ApiExpectedValueTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_step_defaults_to_200(self):
        data = payload({"url": "https://api.example.com/health"}, test_type="api")
        with mock_http(200):
            self.assertEqual((await run_api_test(data))[0], "SUCCESS")
        with mock_http(500):
            self.assertEqual((await run_api_test(data))[0], "FAILED")

    async def test_api_step_honours_explicit_expected_value(self):
        data = payload({"url": "https://api.example.com/missing", "expectedValue": 404}, test_type="api")
        with mock_http(404):
            self.assertEqual((await run_api_test(data))[0], "SUCCESS")


if __name__ == "__main__":
    unittest.main()
