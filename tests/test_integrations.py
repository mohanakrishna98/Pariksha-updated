import base64
import unittest
from unittest.mock import patch

from services.jira import create_failure_issue
from utils.browser import create_browser_context


class FakeBrowser:
    def __init__(self):
        self.context_options = None

    async def new_context(self, **options):
        self.context_options = options
        return options


class FakeBrowserType:
    def __init__(self):
        self.launch_options = None
        self.browser = FakeBrowser()

    async def launch(self, **options):
        self.launch_options = options
        return self.browser


class FakePlaywright:
    def __init__(self):
        self.chromium = FakeBrowserType()
        self.firefox = FakeBrowserType()
        self.webkit = FakeBrowserType()
        self.devices = {
            "iPhone 15": {
                "default_browser_type": "webkit",
                "user_agent": "mobile-agent",
                "viewport": {"width": 393, "height": 852},
                "is_mobile": True,
            }
        }


class FakeJiraResponse:
    def __init__(self, payload=None):
        self.payload = payload or {"key": "PAR-42"}

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeJiraClient:
    def __init__(self, *args, **kwargs):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeJiraResponse()


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_device_descriptor_selects_webkit_and_context_options(self):
        playwright = FakePlaywright()

        browser, context = await create_browser_context(playwright, None, "iPhone 15")

        self.assertIs(browser, playwright.webkit.browser)
        self.assertTrue(playwright.webkit.launch_options["headless"])
        self.assertEqual(context["viewport"], {"width": 393, "height": 852})
        self.assertNotIn("default_browser_type", context)
        self.assertEqual(context["user_agent"], "mobile-agent")

    async def test_jira_failure_creates_issue_and_attaches_screenshot(self):
        screenshot = base64.b64encode(b"png-data").decode("ascii")
        client = FakeJiraClient()
        with patch("services.jira.httpx.AsyncClient", return_value=client):
            issue = await create_failure_issue(
                {
                    "url": "https://example.atlassian.net",
                    "email": "qa@example.com",
                    "apiToken": "secret",
                    "projectKey": "PAR",
                },
                version_id="version-42",
                steps=[{"action": "click", "description": "Submit"}],
                logs=["Step 1 failed"],
                screenshot_base64=screenshot,
            )

        self.assertEqual(issue["key"], "PAR-42")
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(client.calls[0][0].endswith("/rest/api/3/issue"))
        self.assertIn("version-42", str(client.calls[0][1]["json"]))
        self.assertEqual(client.calls[1][1]["headers"]["X-Atlassian-Token"], "no-check")
        self.assertEqual(client.calls[1][1]["files"]["file"][1], b"png-data")

    async def test_jira_rejects_non_https_urls(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            await create_failure_issue(
                {"url": "http://jira.local", "email": "qa@example.com", "apiToken": "secret", "projectKey": "PAR"},
                version_id=None,
                steps=[],
                logs=[],
            )


if __name__ == "__main__":
    unittest.main()
