"""Regression tests for the values and elements that normalized steps act on.

Every test goes through normalize_payload, because the default HTTP 200
expectation leaked into UI steps in the gap between it and the engines.
"""
import json
import unittest
from unittest.mock import patch

import httpx
from playwright.async_api import TimeoutError as PWTimeoutError

from app import normalize_payload
from engines.api import run_api_test
from engines.ui import run_playwright_test


class FakeLocator:
    """A locator holding the elements it matched: dicts of text/value/attributes."""

    events = []  # (action, element id) pairs, reset for each step

    def __init__(self, matches):
        self.matches = matches

    @property
    def first(self):
        return FakeLocator(self.matches[:1])

    def or_(self, other):
        # As in Playwright, the union is in document order, not selector first.
        return FakeLocator([e for e in ALL_ELEMENTS if e in self.matches or e in other.matches])

    def filter(self, has_text):
        return FakeLocator([m for m in self.matches if has_text.lower() in m["text"].lower()])

    async def count(self):
        return len(self.matches)

    async def is_visible(self):
        return bool(self.matches)

    async def wait_for(self, state="visible", timeout=None):
        if state == "hidden" and self.matches:
            raise PWTimeoutError("element is still visible")
        if state == "visible" and not any(not m.get("hidden") for m in self.matches):
            raise PWTimeoutError("no matching element")
        if state == "attached" and not self.matches:
            raise PWTimeoutError("no matching element")

    def record(self, action):
        if not self.matches:
            raise PWTimeoutError("no matching element")
        self.events.append((action, self.matches[0]["id"]))

    async def click(self):
        self.record("click")

    async def fill(self, value):
        self.record("fill")

    async def hover(self):
        self.record("hover")

    async def press(self, key):
        self.record("press")

    async def select_option(self, value, timeout=None):
        self.record("select")

    async def set_input_files(self, path):
        self.record("upload")

    async def scroll_into_view_if_needed(self):
        self.record("scroll")

    async def evaluate(self, expression):
        return {} if "autocomplete" in expression else "input"

    async def input_value(self):
        return self.matches[0]["value"]

    async def get_attribute(self, name):
        return self.matches[0].get(name)


class FakeScope:
    """A document: the page itself or an iframe inside it."""

    ELEMENTS = {}
    FRAMES = {}

    def frame_locator(self, selector):
        return self.FRAMES[selector]()

    def locator(self, selector):
        return FakeLocator([self.ELEMENTS[s] for s in selector.split(", ") if s in self.ELEMENTS])

    def get_by_text(self, text, exact=False):
        # As in Playwright, an empty string matches every element.
        return FakeLocator([e for e in self.ELEMENTS.values() if str(text).lower() in e["text"].lower()])

    def get_by_role(self, role, name="", exact=False):
        if role == "textbox":
            return self.get_by_label(name)
        return FakeLocator([e for e in self.ELEMENTS.values() if e.get("role") == role and name.lower() in e["text"].lower()])

    def get_by_label(self, text, exact=False):
        return FakeLocator([e for e in self.ELEMENTS.values() if "label" in e and text.lower() in e["label"].lower()])

    def get_by_placeholder(self, text, exact=False):
        return FakeLocator([])


class InnerFrame(FakeScope):
    ELEMENTS = {"#pin": {"id": "pin", "text": "", "label": "Pin", "value": ""}}


class PaymentFrame(FakeScope):
    ELEMENTS = {
        "#card": {"id": "card", "text": "", "label": "Card", "value": ""},
        "#pay": {"id": "pay", "text": "Pay now", "role": "button"},
    }
    FRAMES = {"#inner": InnerFrame}


class FakePage(FakeScope):
    FRAMES = {"#payment": PaymentFrame}
    ELEMENTS = {
        "#status": {"text": "LIVE"},
        "#name": {"id": "name", "text": "", "label": "Name", "value": "bob"},
        "#nickname": {"id": "nickname", "text": "", "label": "Nickname", "value": "bobby"},
        "#link": {"text": "Docs", "href": "/docs"},
        "#row": {"text": "Row one"},
        "#row2": {"text": "Row two"},
        "#guide": {"text": "Docs guide", "href": "/guide"},
        "#cv-help": {"id": "cv-help", "text": "Resume tips"},
        "#cv": {"id": "cv", "text": "", "hidden": True},
        "#save": {"id": "save", "text": "Save", "role": "button"},
        "#save-all": {"id": "save-all", "text": "Save all", "role": "button"},
    }

    async def wait_for_load_state(self, state):
        return None

    async def wait_for_timeout(self, timeout):
        return None

    async def screenshot(self, **kwargs):
        return b""


ALL_ELEMENTS = [e for scope in (FakePage, PaymentFrame, InnerFrame) for e in scope.ELEMENTS.values()]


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


STATUS_CODE_KEYS = ("expected_status_code", "expectedStatusCode", "expected_code", "expectedCode")


def mock_http(status_code, body="", requests=None):
    def respond(request):
        if requests is not None:
            requests.append(request)
        return httpx.Response(status_code, text=body)

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    return patch("httpx.AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))


def payload(step, test_type="ui"):
    return normalize_payload({"testCase": {"testType": test_type, "steps": [step]}, "config": {}})


class UiExpectedValueTests(unittest.IsolatedAsyncioTestCase):
    async def run_step(self, **step):
        FakeLocator.events.clear()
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

    async def assert_acts_on(self, event, element_id, **step):
        status, log = await self.run_step(**step)
        self.assertEqual(status, "SUCCESS", log)
        self.assertEqual(FakeLocator.events, [(event, element_id)])

    async def test_click_uses_the_selected_element(self):
        await self.assert_acts_on("click", "save-all", action="click", selector="#save-all")
        # "save" also matches the earlier #save button.
        await self.assert_acts_on("click", "save-all", action="click", selector="#save-all", target="save button")

    async def test_type_uses_the_selected_element(self):
        for action in ("type", "fill"):
            with self.subTest(action=action):
                await self.assert_acts_on("fill", "nickname", action=action, selector="#nickname", value="x")
                await self.assert_acts_on(
                    "fill", "nickname", action=action, selector="#nickname", target="name field", value="x"
                )

    async def test_click_and_type_fall_back_to_the_target(self):
        await self.assert_acts_on("click", "save", action="click", selector="#stale", target="save button")
        await self.assert_acts_on("click", "save", action="click", target="save button")
        await self.assert_acts_on("fill", "nickname", action="type", selector="#stale", target="nickname", value="x")

    async def test_other_actions_use_the_selected_element(self):
        cases = {
            "select": ("select", {"value": "B"}),
            "select_option": ("select", {"value": "B"}),
            "hover": ("hover", {}),
            "press": ("press", {"key": "Enter"}),
            "scroll": ("scroll", {}),
            "remove_from_cart": ("click", {"product": "Mug"}),
        }
        for action, (event, extra) in cases.items():
            with self.subTest(action=action):
                # "save" also matches the earlier #save button.
                await self.assert_acts_on(
                    event, "save-all", action=action, selector="#save-all", target="save changes button", **extra
                )
                await self.assert_acts_on(event, "save-all", action=action, selector="#save-all", **extra)
                await self.assert_acts_on(
                    event, "save", action=action, selector="#stale", target="save changes button", **extra
                )

    async def test_upload_uses_the_selected_input_even_when_hidden(self):
        await self.assert_acts_on("upload", "cv", action="upload", selector="#cv", target="resume", file="cv.pdf")

    async def test_click_with_only_a_stale_selector_fails(self):
        await self.assert_step("FAILED", "no matching element", action="click", selector="#stale")
        self.assertEqual(FakeLocator.events, [])

    async def test_frame_selector_reaches_the_iframe(self):
        for key in (
            "frame_selectors", "frameSelectors", "frame_selector", "frameSelector",
            "iframe_selector", "iframeSelector", "frame",
        ):
            with self.subTest(key=key):
                await self.assert_acts_on("click", "pay", action="click", selector="#pay", **{key: "#payment"})
        await self.assert_step("FAILED", "no matching element", action="click", selector="#pay")

    async def test_iframe_steps(self):
        frame = {"frame_selector": "#payment"}
        await self.assert_acts_on("fill", "card", action="type", target="card field", value="x", **frame)
        await self.assert_acts_on("scroll", "pay", action="scroll", selector="#pay", **frame)
        await self.assert_step("SUCCESS", "Verified 'Pay now'", action="verify_text", value="Pay now", **frame)
        await self.assert_step("FAILED", "no matching element", action="verify_text", value="LIVE", **frame)
        await self.assert_acts_on(
            "fill", "pin", action="type", selector="#pin", value="x", frame_selectors=["#payment", "#inner"]
        )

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

    async def test_verify_text_checks_the_selected_element(self):
        step = {"action": "verify_text", "selector": "#status"}
        await self.assert_step("SUCCESS", "Verified 'live'", value="live", **step)
        await self.assert_step("FAILED", "no matching element", value="DOWN", **step)
        # Present on the page, but in another element.
        await self.assert_step("FAILED", "no matching element", value="Row one", **step)

    async def test_verify_text_does_not_expect_the_target_name_as_text(self):
        await self.assert_step(
            "SUCCESS", "Verified '#status'", action="verify_text", selector="#status", target="status banner"
        )

    async def test_assert_value_reads_the_selected_element(self):
        step = {"action": "assert_value", "selector": "#nickname", "value": "bobby"}
        await self.assert_step("SUCCESS", "Verified field value", **step)
        # "name" also matches the earlier #name input.
        await self.assert_step("SUCCESS", "Verified field value", target="name", **step)

    async def test_assert_attribute_reads_the_selected_element(self):
        step = {"action": "assert_attribute", "selector": "#guide", "attribute": "href", "value": "/guide"}
        await self.assert_step("SUCCESS", "Verified attribute", **step)
        # "Docs" also matches the earlier #link.
        await self.assert_step("SUCCESS", "Verified attribute", target="Docs", **step)

    async def test_visibility_checks_the_selected_element(self):
        step = {"selector": "#missing", "target": "LIVE"}
        await self.assert_step("FAILED", "no matching element", action="assert_visible", **step)
        await self.assert_step("SUCCESS", "is hidden", action="assert_hidden", **step)

    async def test_assert_count_counts_all_selector_matches(self):
        step = {"action": "assert_count", "selector": "#row, #row2"}
        await self.assert_step("SUCCESS", "Verified count is 2", value="2", **step)
        await self.assert_step("SUCCESS", "Verified count is 2", value="2", target="LIVE", **step)

    async def test_assertions_without_selector_still_use_the_target(self):
        await self.assert_step("SUCCESS", "Verified field value", action="assert_value", target="nickname", value="bobby")
        await self.assert_step("SUCCESS", "is visible", action="assert_visible", target="LIVE")
        await self.assert_step("SUCCESS", "is visible", action="assert_visible", selector=":root", target="LIVE")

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

    async def test_api_assert_honours_status_code_fields(self):
        for key in STATUS_CODE_KEYS:
            step = {"action": "api_assert", "url": "https://api.example.com/missing", key: 404}
            with self.subTest(key=key):
                with mock_http(404):
                    await self.assert_step("SUCCESS", "passed for HTTP 404", **step)
                with mock_http(200):
                    await self.assert_step("FAILED", "expected 404, got 200", **step)

    async def test_api_steps_send_the_body_without_asserting_on_it(self):
        for action in ("api_request", "api_assert"):
            for key in ("data", "payload", "body"):
                requests = []
                step = {"action": action, "url": "https://api.example.com/users", "method": "POST", key: {"name": "bob"}}
                with self.subTest(action=action, key=key), mock_http(200, requests=requests):
                    await self.assert_step("SUCCESS", "HTTP 200", **step)
                    self.assertEqual(json.loads(requests[0].content), {"name": "bob"})

    async def test_text_data_is_not_sent_as_a_body(self):
        requests = []
        with mock_http(200, requests=requests):
            await self.assert_step("SUCCESS", "HTTP 200", action="api_assert", url="https://api.example.com/", data="ok")
        self.assertEqual(requests[0].content, b"")

    async def test_status_code_fields_do_not_affect_ui_assertions(self):
        for key in STATUS_CODE_KEYS:
            with self.subTest(key=key):
                await self.assert_step(
                    "SUCCESS", "Verified 'LIVE'", action="verify_text", value="LIVE", **{key: 404}
                )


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

    async def test_api_step_honours_status_code_fields(self):
        for key in STATUS_CODE_KEYS:
            data = payload({"url": "https://api.example.com/missing", key: 404}, test_type="api")
            with self.subTest(key=key):
                with mock_http(404):
                    self.assertEqual((await run_api_test(data))[0], "SUCCESS")
                with mock_http(200):
                    self.assertEqual((await run_api_test(data))[0], "FAILED")

    async def test_api_step_sends_method_and_body(self):
        for method_key in ("method", "verb"):
            for key in ("data", "payload", "body"):
                requests = []
                step = {"url": "https://api.example.com/users", method_key: "POST", key: {"name": "bob"}}
                with self.subTest(method_key=method_key, key=key), mock_http(200, requests=requests):
                    await run_api_test(payload(step, test_type="api"))
                    self.assertEqual(requests[0].method, "POST")
                    self.assertEqual(json.loads(requests[0].content), {"name": "bob"})


if __name__ == "__main__":
    unittest.main()
