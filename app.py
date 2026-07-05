import os
import base64
from quart import Quart, request, jsonify  # type: ignore
from playwright.async_api import async_playwright

# --- Modules ---
from config import check_env_keys, logger
from utils.auth import require_token
from utils.browser import create_browser_context, apply_playwright_stealth
from engines.api import run_api_test
from engines.load import run_load_test
from engines.ui import run_playwright_test
from services.ai_vision import analyze_ui_ux_with_ai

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
# API Routes
# ---------------------------------------------------------------------------

@app.route("/")
async def home():
    return "Pariksha Executor is LIVE — API, Load, UI, and UI/UX capabilities ready.", 200


@app.route("/run-test", methods=["POST"])
@require_token
async def run_test():
    try:
        data      = await request.get_json(force=True)
        test_type = data.get("test_type", "regression").lower()

        if test_type == "api":
            status, logs = await run_api_test(data)
            return jsonify({"status": status, "actualResults": "\n".join(logs), "screenshotBase64": None})

        elif test_type == "load":
            virtual_users = int(data.get("virtual_users", 5))
            status, logs  = await run_load_test(data, virtual_users=virtual_users)
            return jsonify({"status": status, "actualResults": "\n".join(logs), "screenshotBase64": None})

        else:
            # Matches regression, ui_ux_assessment, or standard UI tests
            status, logs, screenshot = await run_playwright_test(data)

            if test_type == "ui_ux_assessment" and screenshot:
                # Perform AI-based UI/UX analysis
                provider = data.get("ai_provider", "openai")
                feedback = await analyze_ui_ux_with_ai(screenshot, provider=provider)
                logs.append(f"AI UX Feedback ({provider}): {feedback}")

            return jsonify({"status": status, "actualResults": "\n".join(logs), "screenshotBase64": screenshot})

    except Exception as e:
        logger.exception("Unhandled error in /run-test")
        return jsonify({"status": "ERROR", "actualResults": str(e)}), 500


@app.route("/scan", methods=["POST"])
@require_token
async def scan():
    try:
        data = await request.get_json(force=True)
        url  = data.get("url")
        if not url:
            return jsonify({"status": "ERROR", "message": "'url' field is required"}), 400

        async with async_playwright() as p:
            browser, context = await create_browser_context(p, "chromium")
            page = await context.new_page()
            await apply_playwright_stealth(page)

            await page.goto(url, wait_until="domcontentloaded")
            await page.wait_for_load_state("networkidle")

            screenshot_bytes = await page.screenshot(full_page=False)
            debug_b64        = base64.b64encode(screenshot_bytes).decode("utf-8")
            dna_map          = await page.aria_snapshot()

            await browser.close()

        return jsonify({
            "status":           "SUCCESS",
            "url":              url,
            "dna_map":          dna_map,
            "debug_screenshot": debug_b64,
        })

    except Exception as e:
        logger.exception("Scan failed for URL: %s", data.get("url", "unknown"))
        return jsonify({"status": "ERROR", "message": str(e)}), 500

# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)