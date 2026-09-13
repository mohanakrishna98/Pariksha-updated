import os
import base64
import time
from quart import Quart, request, jsonify  # type: ignore
from playwright.async_api import async_playwright

# --- Modules ---
from config import check_env_keys, logger
from utils.auth import require_token
from utils.browser import create_browser_context, apply_playwright_stealth
from engines.api import run_api_test
from engines.load import run_load_test
from engines.ui import run_playwright_test

# ---------------------------------------------------------------------------
# App Setup
# ---------------------------------------------------------------------------
app = Quart(__name__)

@app.after_request
async def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET,POST,OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Authorization,Content-Type"
    return response

# Validate environment variables on startup
check_env_keys()


# ---------------------------------------------------------------------------
# Payload Normalization
# ---------------------------------------------------------------------------
# BuildAI's executeTestProxy sends: { testCase, config, runId }
# rather than a flat { test_type, steps, browser, ... } object.
# This layer adapts whatever shape arrives into what the engines expect,
# without requiring any changes on the BuildAI/TypeScript side.

def _first_present(d: dict, *keys, default=None):
    """Return the first non-empty value found among several possible key names."""
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d.get(k)
    return default


def _normalize_step(step: dict) -> dict:
    """Map a step object (however BuildAI names its fields) onto the
    action / target_description / selector / value / url keys engines/ui.py expects."""
    if not isinstance(step, dict):
        return {}

    action_raw = _first_present(
        step, "action", "actionType", "stepType", "type", default=""
    )
    action = str(action_raw).strip().lower().replace(" ", "_")

    normalized = {
        "action": action,
        "target_description": _first_present(
            step, "target_description", "targetDescription", "target", default=""
        ),
        "selector": _first_present(
            step, "selector", "cssSelector", "css_selector", default=""
        ),
        "value": _first_present(
            step, "value", "data", "inputValue", "input_value",
            "expectedText", "expected_text", "assertValue", "assertText", default=""
        ),
        "description": _first_present(step, "description", "notes", default=""),
        "url": _first_present(step, "url", default=""),
        "method": _first_present(step, "method", default="GET"),
        "expected_value": _first_present(step, "expected_value", "expectedValue", default=200),
    }

    # Preserve optional action-specific fields used by generic UI workflows.
    for key in (
        "product", "product_name", "item", "item_selector", "cart_item_selector", "count_selector",
        "expected_count", "after_count", "attribute", "attribute_name",
        "expected_url", "expected_title", "key", "file", "file_path", "amount",
    ):
        value = _first_present(step, key)
        if value not in (None, ""):
            normalized[key] = value
    return normalized


def normalize_payload(raw: dict) -> dict:
    """
    Accepts either:
      - the flat shape: { test_type, steps, browser, virtual_users, ... }
      - or BuildAI's shape: { testCase: {...}, config: {...}, runId }
    and returns a flat dict the engines can consume directly.
    """
    raw = raw or {}
    test_case = raw.get("testCase") if isinstance(raw.get("testCase"), dict) else {}
    config    = raw.get("config") if isinstance(raw.get("config"), dict) else {}

    # Prefer nested testCase/config values, fall back to top-level (flat) values.
    source_for_type = test_case or raw
    test_type = _first_present(
        source_for_type, "test_type", "testType", "category", "type", default="regression"
    )

    steps_raw = _first_present(test_case or raw, "steps", "executionSteps", "testSteps", default=[])
    if not isinstance(steps_raw, list):
        steps_raw = []
    steps = [_normalize_step(s) for s in steps_raw]

    browser_choice = _first_present(config, "browser", default=raw.get("browser", "chromium"))
    virtual_users  = _first_present(config, "virtual_users", "virtualUsers", default=raw.get("virtual_users", 5))

    return {
        "test_type": str(test_type).lower(),
        "steps": steps,
        "browser": browser_choice,
        "virtual_users": virtual_users,
        "runId": raw.get("runId"),
        "testCase": test_case,
        "config": config,
    }


def _build_execution_response(status: str, logs: list[str], screenshot: str | None, started_at: float, extra: dict | None = None):
    payload = {
        "status": status,
        "actualResults": "\n".join(logs),
        "screenshotBase64": screenshot,
        "log": logs,
        "errorMessage": None if status in {"SUCCESS", "SUCCESS"} else "\n".join(logs),
        "executionTime": round((time.perf_counter() - started_at) * 1000, 2),
        "videoUrl": None,
    }
    if extra:
        payload.update(extra)
    return payload


async def _get_dna_map(page):
    """Return an accessibility snapshot, with a DOM fallback for older Playwright builds."""
    aria_snapshot = getattr(page, "aria_snapshot", None)
    if callable(aria_snapshot):
        return await aria_snapshot()

    return await page.evaluate("""
        () => Array.from(document.querySelectorAll('body *')).map((element) => ({
            tag: element.tagName.toLowerCase(),
            role: element.getAttribute('role') || '',
            name: element.getAttribute('aria-label') || element.innerText?.trim().slice(0, 120) || '',
            selector: element.id ? `#${element.id}` : ''
        })).filter((element) => element.name || element.role || element.selector)
    """)


def _limit_dna_map(dna_map, max_chars: int = 700_000):
    """Keep the scan response below downstream request-size limits."""
    if isinstance(dna_map, str) and len(dna_map) > max_chars:
        return dna_map[:max_chars] + "\n... DNA map truncated ..."
    return dna_map


# ---------------------------------------------------------------------------
# API Routes
# ---------------------------------------------------------------------------

@app.route("/")
async def home():
    return "Pariksha Executor is LIVE — API, Load, UI, and UI/UX capabilities ready.", 200


@app.route("/health", methods=["GET"])
async def health():
    return jsonify({"status": "ok", "service": "pariksha-executor"}), 200


@app.route("/run-test", methods=["POST"])
@app.route("/execute-test", methods=["POST"])
@require_token
async def run_test():
    started_at = time.perf_counter()
    try:
        raw_data = await request.get_json(force=True)
        data     = normalize_payload(raw_data)

        logger.info("Normalized payload: test_type=%s, step_count=%d", data["test_type"], len(data["steps"]))

        test_type = data["test_type"]

        if test_type == "api":
            status, logs = await run_api_test(data)
            return jsonify(_build_execution_response(status, logs, None, started_at))

        elif test_type == "load":
            virtual_users = int(data.get("virtual_users", 5))
            status, logs  = await run_load_test(data, virtual_users=virtual_users)
            return jsonify(_build_execution_response(status, logs, None, started_at))

        else:
            status, logs, screenshot = await run_playwright_test(data)
            return jsonify(_build_execution_response(status, logs, screenshot, started_at))

    except Exception as e:
        logger.exception("Unhandled error in /run-test")
        return jsonify(_build_execution_response("ERROR", [str(e)], None, started_at, {"errorMessage": str(e)})), 500


@app.route("/scan", methods=["POST"])
@require_token
async def scan():
    data = {}
    try:
        data = await request.get_json(force=True)
        url  = data.get("url")
        if not url:
            return jsonify({"status": "ERROR", "message": "'url' field is required"}), 400
        include_screenshot = bool(data.get("include_screenshot", False))

        async with async_playwright() as p:
            browser, context = await create_browser_context(p, "chromium")
            page = await context.new_page()
            await apply_playwright_stealth(page)

            await page.goto(url, wait_until="domcontentloaded")
            await page.wait_for_load_state("networkidle")

            dna_map = _limit_dna_map(await _get_dna_map(page))

            debug_b64 = None
            if include_screenshot:
                screenshot_bytes = await page.screenshot(
                    full_page=False, type="jpeg", quality=50
                )
                debug_b64 = base64.b64encode(screenshot_bytes).decode("ascii")

            await browser.close()

        return jsonify({
            "status":           "SUCCESS",
            "url":              url,
            "dna_map":          dna_map,
            **({"debug_screenshot": debug_b64} if include_screenshot else {}),
        })

    except Exception as e:
        logger.exception("Scan failed for URL: %s", data.get("url", "unknown") if isinstance(data, dict) else "unknown")
        return jsonify({"status": "ERROR", "message": str(e)}), 500

# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)