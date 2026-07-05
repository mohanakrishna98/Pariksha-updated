import httpx

async def run_api_test(test_data: dict) -> tuple[str, list[str]]:
    """Handles headless HTTP requests for backend testing."""
    results = []
    status = "SUCCESS"
    steps = test_data.get("steps", [])

    async with httpx.AsyncClient(timeout=10) as client:
        for i, step in enumerate(steps):
            method        = step.get("method", "GET").upper()
            url           = step.get("url") or step.get("value", "")
            payload       = step.get("data") or None
            expected_code = int(step.get("expected_value", 200))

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