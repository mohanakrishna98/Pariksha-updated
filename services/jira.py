import base64
from urllib.parse import urlsplit

import httpx


async def create_failure_issue(
    integration: dict,
    *,
    version_id: str | None,
    steps: list[dict],
    logs: list[str],
    screenshot_base64: str | None = None,
) -> dict:
    """Create a Jira issue for a failed run and attach its screenshot when available."""
    base_url = str(integration.get("url") or integration.get("jiraUrl") or "").rstrip("/")
    email = integration.get("email")
    token = integration.get("apiToken") or integration.get("token")
    project_key = integration.get("projectKey") or integration.get("project_key")
    issue_type = integration.get("issueType") or "Bug"
    parsed_url = urlsplit(base_url)

    if parsed_url.scheme != "https" or not parsed_url.netloc or parsed_url.username or parsed_url.password:
        raise ValueError("Jira URL must be a valid HTTPS URL")
    if not email or not token or not project_key:
        raise ValueError("Jira email, API token, and project key are required")

    screenshot = None
    if screenshot_base64:
        screenshot = base64.b64decode(screenshot_base64, validate=True)
        if len(screenshot) > 10 * 1024 * 1024:
            raise ValueError("Failure screenshot exceeds the 10 MB Jira attachment limit")

    step_text = "\n".join(
        f"{index}. {step.get('description') or step.get('action') or 'Test step'}"
        for index, step in enumerate(steps, start=1)
    ) or "No test steps were provided."
    failure_text = "\n".join(logs) or "The test failed without additional logs."
    description = "\n".join((
        f"Pariksha test version: {version_id or 'unspecified'}",
        "",
        "Test steps:",
        step_text,
        "",
        "Failure details:",
        failure_text,
    ))
    fields = {
        "project": {"key": project_key},
        "summary": f"Pariksha test failure: {version_id or 'unspecified'}",
        "issuetype": {"name": issue_type},
        "description": {
            "type": "doc",
            "version": 1,
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": description}]}],
        },
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"{base_url}/rest/api/3/issue",
            auth=(email, token),
            json={"fields": fields},
        )
        response.raise_for_status()
        issue = response.json()
        issue_key = issue.get("key")
        if not issue_key:
            raise RuntimeError("Jira did not return an issue key")

        if screenshot_base64:
            attachment_response = await client.post(
                f"{base_url}/rest/api/3/issue/{issue_key}/attachments",
                auth=(email, token),
                headers={"X-Atlassian-Token": "no-check"},
                files={"file": ("pariksha-failure.png", screenshot, "image/png")},
            )
            attachment_response.raise_for_status()

    return {"key": issue_key, "url": f"{base_url}/browse/{issue_key}"}
