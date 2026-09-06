import unittest

from engines.ui import (
    _click_and_handle_new_tab,
    _coerce_bool,
    _frame_selectors,
    _set_checkbox_state,
    _step_scope,
)


class FakeLocator:
    def __init__(self, *, checked=False, tag_name="input"):
        self.checked = checked
        self.tag_name = tag_name
        self.clicked = False
        self.activated = False
        self.first = self

    async def click(self):
        self.clicked = True

    async def check(self):
        self.checked = True
        self.activated = True

    async def uncheck(self):
        self.checked = False
        self.activated = True

    async def wait_for(self, **kwargs):
        return None

    async def evaluate(self, expression):
        if "checked" in expression:
            return self.checked
        return self.tag_name

    async def text_content(self):
        return "Details"


class FakePage:
    def __init__(self):
        self.locator_instance = FakeLocator()
        self.context = type("Context", (), {})()
        self.context.new_page = self._new_page
        self.context.wait_for_event = self._wait_for_event
        self.new_page = None

    async def _new_page(self):
        self.new_page = FakePage()
        self.new_page.locator_instance = FakeLocator(tag_name="div")
        self.new_page.text_content = "Details"
        return self.new_page

    async def _wait_for_event(self, event_name, timeout=None):
        return await self._new_page()

    def locator(self, selector):
        return self.locator_instance

    def get_by_role(self, role, name=None, exact=False):
        return self.locator_instance

    def get_by_text(self, text, exact=False):
        return self.locator_instance

    def frame_locator(self, selector):
        return FakeFrameScope(selector)

    async def wait_for_load_state(self, state):
        return None

    async def wait_for_timeout(self, timeout):
        return None

    async def evaluate(self, expression):
        return "input"


class FakeFrameScope:
    def __init__(self, selector, parent=None):
        self.selector = selector
        self.parent = parent
        self.frame_selectors = [selector] if parent is None else parent.frame_selectors + [selector]

    def frame_locator(self, selector):
        return FakeFrameScope(selector, parent=self)


class UiEngineTests(unittest.IsolatedAsyncioTestCase):
    def test_coerce_bool_handles_string_values(self):
        self.assertFalse(_coerce_bool("false"))
        self.assertTrue(_coerce_bool("checked"))

    async def test_set_checkbox_state_checks_the_control(self):
        page = FakePage()

        result = await _set_checkbox_state(page, "#notify", "Enable notifications", checked=True)

        self.assertTrue(result["checked"])
        self.assertTrue(page.locator_instance.checked)

    async def test_click_and_handle_new_tab_returns_new_page_details(self):
        page = FakePage()

        result = await _click_and_handle_new_tab(page, "a", "Open details", expected_text="Details")

        self.assertTrue(result["opened_new_tab"])
        self.assertEqual(result["new_tab_text"], "Details")

    def test_step_scope_supports_nested_iframes(self):
        page = FakePage()

        self.assertEqual(_frame_selectors({"frame_selector": "#payment"}), ["#payment"])
        scope = _step_scope(page, {"frame_selectors": ["#outer", "iframe.checkout"]})

        self.assertEqual(scope.frame_selectors, ["#outer", "iframe.checkout"])


if __name__ == "__main__":
    unittest.main()
