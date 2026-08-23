import httpx


def _get_expected_code(step: dict) -> int:
    for key in ("expected_status_code", "expectedStatusCode", "expected_code", "expectedCode", "expected_value"):
        value = step.get(key)
        if value in (None, ""):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return 200


async def run_api_test(test_data: dict) -> tuple[str, list[str]]:
    """Handles headless HTTP requests for backend testing."""
    results = []
    status = "SUCCESS"
    steps = test_data.get("steps", [])

    async with httpx.AsyncClient(timeout=10) as client:
        for i, step in enumerate(steps):
            method = (step.get("method") or step.get("verb") or "GET").upper()
            url = step.get("url") or step.get("value") or ""
            payload = step.get("data") or step.get("payload") or step.get("body") or None
            expected_code = _get_expected_code(step)

            if not url:
                results.append(f"Step {i+1}: SKIPPED — no URL provided")
                continue

            try:
                response = await client.request(method, url, json=payload)
                if response.status_code == expected_code:
                    results.append(
                        f"Step {i+1}: {method} {url} — PASSED (HTTP {response.status_code})"
                    )
                else:
                    status = "FAILED"
                    results.append(
                        f"Step {i+1}: {method} {url} — FAILED "
                        f"(expected {expected_code}, got {response.status_code})"
                    )
            except Exception as e:
                status = "FAILED"
                results.append(f"Step {i+1}: {method} {url} — ERROR: {e}")

    return status, results