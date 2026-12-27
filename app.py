import os
import base64
import hmac
import time
from quart import Quart, request, jsonify  # type: ignore
from playwright.async_api import async_playwright

# --- Modules ---
from config import (
    BUILDAI_APP_ID, BUILDAI_BASE_URL, DATABASE_URL, EXTERNAL_API_KEY, TEST_UPLOAD_DIR, check_env_keys, logger,
)
from tenancy import db as tenancy_db
from tenancy.access import authorize_execution
from tenancy.errors import ApiError
from tenancy import records as _tenancy_records  # noqa: F401  (registers its routes)
from tenancy.routes import api as tenancy_api
from utils.auth import require_token
from utils.browser import create_browser_context, apply_playwright_stealth
from utils.guards import require_web_url
from engines.api import run_api_test
from engines.load import run_load_test
from engines.ui import run_playwright_test
from services.jira import create_failure_issue

# ---------------------------------------------------------------------------
# App Setup
# ---------------------------------------------------------------------------
app = Quart(__name__)

@app.after_request
async def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET,POST,PATCH,DELETE,OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Authorization,Content-Type,X-API-KEY"
    return response

# Validate environment variables on startup
check_env_keys()

tenancy_db.configure(DATABASE_URL, BUILDAI_APP_ID, BUILDAI_BASE_URL)
app.register_blueprint(tenancy_api)
app.before_serving(tenancy_db.create_tables)
app.after_serving(tenancy_db.dispose)


@app.errorhandler(ApiError)
async def handle_api_error(error: ApiError):
    return jsonify({"error": error.message}), error.status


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
        "method": _first_present(step, "method", "verb", default="GET"),
        "expected_value": _first_present(step, "expected_value", "expectedValue", default=""),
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

    # engines/ui.py accepts one selector or a list (nested iframes) under this key.
    frame_selectors = _first_present(
        step, "frame_selectors", "frameSelectors", "frame_selector", "frameSelector",
        "iframe_selector", "iframeSelector", "frame"
    )
    if frame_selectors is not None:
        normalized["frame_selectors"] = frame_selectors

    # API-only fields. They stay out of "expected_value" and "data", which
    # assertions read as the expected text.
    status_code = _first_present(
        step, "expected_status_code", "expectedStatusCode", "expected_code", "expectedCode"
    )
    if status_code is not None:
        normalized["expected_status_code"] = status_code

    # "data" is also an alias for a step's text value, so only structured data is a body.
    data = step.get("data")
    body = data if data and isinstance(data, (dict, list)) else _first_present(step, "payload", "body")
    if body is not None:
        normalized["payload"] = body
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

    device_name = _first_present(config, "device", "deviceName", "device_name", default=raw.get("device"))
    browser_choice = _first_present(config, "browser", default=raw.get("browser"))
    if browser_choice is None:
        browser_choice = None if device_name else "chromium"
    virtual_users  = _first_present(config, "virtual_users", "virtualUsers", default=raw.get("virtual_users", 5))
    concurrency = _first_present(config, "concurrency", default=raw.get("concurrency", 5))
    jira = _first_present(config, "jira", "jiraConfig", default=raw.get("jira"))
    trace_upload_url = _first_present(config, "traceUploadUrl", "trace_upload_url", default=raw.get("traceUploadUrl"))
    trace_public_url = _first_present(
        config, "tracePublicUrl", "traceUrl", "trace_url", default=raw.get("tracePublicUrl", raw.get("traceUrl"))
    )

    return {
        "test_type": str(test_type).lower(),
        "steps": steps,
        "browser": browser_choice,
        "device": device_name,
        "virtual_users": virtual_users,
        "concurrency": concurrency,
        "jira": jira if isinstance(jira, dict) else None,
        "traceUploadUrl": trace_upload_url,
        "tracePublicUrl": trace_public_url,
        "versionId": _first_present(raw, "versionId", "version_id"),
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


async def _execute_test_payload(data: dict, started_at: float, extra: dict | None = None):
    test_type = data["test_type"]
    screenshot = None

    if test_type == "api":
        status, logs = await run_api_test(data)
    elif test_type == "load":
        virtual_users = int(data.get("virtual_users", 5))
        concurrency = int(data.get("concurrency", virtual_users))
        status, logs = await run_load_test(data, virtual_users=virtual_users, concurrency=concurrency)
    else:
        status, logs, screenshot = await run_playwright_test(data)

    response_extra = dict(extra or {})
    if data.get("traceUrl"):
        response_extra["traceUrl"] = data["traceUrl"]

    jira_integration = data.get("jira")
    if status in {"FAILED", "ERROR"} and isinstance(jira_integration, dict):
        try:
            issue = await create_failure_issue(
                jira_integration,
                version_id=data.get("versionId"),
                steps=data.get("steps", []),
                logs=logs,
                screenshot_base64=screenshot,
            )
            response_extra["jiraIssueUrl"] = issue["url"]
            logs.append(f"Jira issue created: {issue['key']}")
        except Exception as jira_error:
            logger.warning("Jira sync failed (%s)", type(jira_error).__name__)
            logs.append("Jira sync failed; check the integration configuration.")

    return jsonify(_build_execution_response(status, logs, screenshot, started_at, response_extra))


@app.route("/run-test", methods=["POST"])
@app.route("/execute-test", methods=["POST"])
@require_token
async def run_test():
    started_at = time.perf_counter()
    org_id = await authorize_execution(await request.get_json(force=True, silent=True))
    try:
        raw_data = await request.get_json(force=True)
        data     = normalize_payload(raw_data)
        if org_id:
            data["uploadRoot"] = os.path.join(TEST_UPLOAD_DIR, org_id)

        logger.info("Normalized payload: test_type=%s, step_count=%d", data["test_type"], len(data["steps"]))

        return await _execute_test_payload(data, started_at)

    except Exception as e:
        logger.exception("Unhandled error in /run-test")
        return jsonify(_build_execution_response("ERROR", [str(e)], None, started_at, {"errorMessage": str(e)})), 500


@app.route("/api/external/run", methods=["POST"])
async def external_run():
    started_at = time.perf_counter()
    if not EXTERNAL_API_KEY:
        return jsonify({"error": "External API key is not configured"}), 503

    supplied_key = request.headers.get("X-API-KEY", "")
    if not hmac.compare_digest(supplied_key, EXTERNAL_API_KEY):
        return jsonify({"error": "Unauthorized"}), 401

    raw_data = await request.get_json(silent=True)
    if not isinstance(raw_data, dict):
        return jsonify({"error": "A JSON request body is required"}), 400

    version_id = _first_present(raw_data, "versionId", "version_id")
    if not version_id:
        return jsonify({"error": "'versionId' is required"}), 400
    if not any(key in raw_data for key in ("testCase", "steps", "executionSteps", "testSteps")):
        return jsonify({"error": "A testCase or steps definition is required with versionId"}), 400

    try:
        data = normalize_payload(raw_data)
        if tenancy_db.enabled():
            # This key belongs to no organization, so it gets no run's OTP and no uploaded files.
            data["runId"] = None
            data["uploadRoot"] = os.path.join(TEST_UPLOAD_DIR, "external")
        return await _execute_test_payload(data, started_at, {"versionId": version_id})
    except Exception as e:
        logger.exception("Unhandled error in /api/external/run for version %s", version_id)
        return jsonify(_build_execution_response("ERROR", [str(e)], None, started_at, {"versionId": version_id, "errorMessage": str(e)})), 500


@app.route("/scan", methods=["POST"])
@require_token
async def scan():
    data = {}
    await authorize_execution(await request.get_json(force=True, silent=True))
    try:
        data = await request.get_json(force=True)
        url  = data.get("url")
        if not url:
            return jsonify({"status": "ERROR", "message": "'url' field is required"}), 400
        require_web_url(url)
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