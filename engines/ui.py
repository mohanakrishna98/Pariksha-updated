import re
import base64
import os
import tempfile
import httpx
from playwright.async_api import async_playwright, TimeoutError as PWTimeoutError
from utils.browser import create_browser_context, apply_playwright_stealth
from utils.guards import require_web_url, resolve_upload
from config import BUILD_AI_API_TOKEN, BUILD_AI_API_URL, BUILD_AI_TEST_RUN_URL, logger


def _frame_selectors(step: dict) -> list[str]:
    """Return iframe selectors configured for a step, including nested frames."""
    selectors = step.get("frame_selectors")
    if selectors in (None, ""):
        selectors = step.get("frame_selector") or step.get("iframe_selector") or step.get("frame")
    if isinstance(selectors, str):
        return [selectors] if selectors.strip() else []
    if isinstance(selectors, (list, tuple)):
        return [str(selector).strip() for selector in selectors if str(selector).strip()]
    return []


def _step_scope(page, step: dict):
    """Return the page or a frame locator for the step's target document."""
    scope = page
    for selector in _frame_selectors(step):
        scope = scope.frame_locator(selector)
    return scope


async def _set_checkbox_state(scope, selector: str, description: str, checked: bool) -> dict:
    """Set a checkbox or toggle control to the requested state."""
    loc = scope.locator(selector).first if selector else scope.locator("input[type='checkbox']").first
    await loc.wait_for(state="visible", timeout=5000)
    tag_name = (await loc.evaluate("el => el.tagName.toLowerCase()")) or ""

    if tag_name == "input":
        current = await loc.evaluate("el => el.checked")
        if current != checked:
            if checked:
                if hasattr(loc, "check"):
                    await loc.check()
                else:
                    await loc.click()
            else:
                if hasattr(loc, "uncheck"):
                    await loc.uncheck()
                else:
                    await loc.click()
    else:
        await loc.click()

    return {"selector": selector, "description": description, "checked": checked}


async def _click_and_handle_new_tab(page, selector: str, description: str, expected_text: str | None = None, scope=None) -> dict:
    """Click an element that opens a new tab and optionally read visible text from it."""
    scope = scope or page
    loc = scope.locator(selector).first if selector else scope.locator("a").first
    await loc.wait_for(state="visible", timeout=5000)
    await loc.click()

    new_page = await page.context.wait_for_event("page", timeout=5000)
    await new_page.wait_for_load_state("networkidle")

    new_tab_text = None
    if expected_text:
        text = await new_page.locator("body").text_content()
        new_tab_text = text if expected_text.lower() in (text or "").lower() else None

    return {
        "selector": selector,
        "description": description,
        "opened_new_tab": True,
        "new_tab_text": new_tab_text,
    }

def _extract_quoted(text: str) -> str:
    if not text:
        return ""
    match = re.search(r"'([^']+)'", text) or re.search(r'"([^"]+)"', text)
    return match.group(1) if match else ""

def _short_name(desc: str, strip_words=None) -> str:
    strip_words = strip_words or [
        " input field", " text box", " textbox", " field", " box", " input", " button", " dropdown"
    ]
    clean = (desc or "").lower()
    for word in strip_words:
        clean = clean.replace(word, "")
    clean = clean.strip()
    return clean or desc

def _first_word(clean: str) -> str:
    parts = clean.split()
    return parts[0] if parts else clean

def _extract_timeout_detail(e: Exception) -> str:
    text = str(e).strip()
    for line in text.splitlines():
        line = line.strip()
        if line.lower().startswith("waiting for"):
            return line
    return text.splitlines()[0] if text else "Timeout exceeded"


def _coerce_bool(value, default=True) -> bool:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on", "checked"}


def _coerce_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _step_value(step: dict, *keys, default=""):
    for key in keys:
        value = step.get(key)
        if value not in (None, ""):
            return value
    return default


def _has_selector(selector: str | None) -> bool:
    """":root" is a placeholder for "no specific element"."""
    return bool(selector) and selector.lower() != ":root"


def _fuzzy_locator(scope, description: str, role: str | None = None):
    """Match elements by accessible text, tolerating imprecise descriptions."""
    clean_name = _short_name(description)
    first_word = _first_word(clean_name)
    if role:
        fuzzy_loc = scope.get_by_role(role, name=clean_name, exact=False)
    else:
        fuzzy_loc = scope.get_by_text(clean_name, exact=False)

    if first_word and first_word != clean_name:
        fuzzy_loc = fuzzy_loc.or_(scope.get_by_text(first_word, exact=False))
    return fuzzy_loc


async def _action_locator(scope, selector: str, description: str, fuzzy_loc, state: str = "visible"):
    """Pick the element to act on: the selector's own match when it reaches `state`,
    otherwise the fuzzy match, so a stale selector can still be recovered."""
    if not _has_selector(selector):
        return fuzzy_loc.first
    exact_loc = scope.locator(selector)
    if not description:
        # Empty text matches every element, so there is nothing to fall back to.
        return exact_loc.first
    try:
        # A plain "selector or fuzzy" locator would take whichever is first in the DOM.
        await exact_loc.first.wait_for(state=state, timeout=2000)
        return exact_loc.first
    except PWTimeoutError:
        return exact_loc.or_(fuzzy_loc).first


async def _locator_for(scope, selector: str, description: str, role: str | None = None, state: str = "visible"):
    """Locate an action's target from an explicit selector and accessible text."""
    return await _action_locator(scope, selector, description, _fuzzy_locator(scope, description, role), state)


def _assertion_locator(scope, selector: str, description: str, role: str | None = None):
    """Locate an assertion's target. An explicit selector is exact: falling back
    to another element would let the assertion pass or fail for the wrong reason."""
    if _has_selector(selector):
        return scope.locator(selector).first
    return _fuzzy_locator(scope, description, role).first


async def _assert_cart_item_removed(scope, step: dict) -> str:
    """Assert that a product is absent or that the cart count decreased."""
    product = _step_value(step, "product", "product_name", "item", "target_description")
    item_selector = _step_value(step, "item_selector", "cart_item_selector")
    expected_count = _coerce_int(_step_value(step, "expected_count", "after_count", default=None))

    if expected_count is not None:
        count_selector = _step_value(step, "count_selector", default="[data-cart-count], .cart-count, #cart-count")
        count_loc = scope.locator(count_selector).first
        await count_loc.wait_for(state="visible", timeout=7000)
        actual_count = _coerce_int(await count_loc.text_content())
        if actual_count != expected_count:
            raise AssertionError(f"Expected cart count {expected_count}, got {actual_count}")
        return f"cart count is {actual_count}"

    if not product and not item_selector:
        raise ValueError("Cart assertion needs product/item or expected_count")

    if item_selector:
        item_loc = scope.locator(item_selector).first
    else:
        item_loc = scope.get_by_text(str(product), exact=False).first

    if await item_loc.count() > 0 and await item_loc.is_visible():
        raise AssertionError(f"Cart item '{product}' is still visible")
    return f"cart item '{product}' is removed"

async def _run_api_step(step: dict, client: httpx.AsyncClient) -> tuple[int, str]:
    method = (step.get("method") or step.get("verb") or "GET").upper()
    url = step.get("url") or step.get("value") or ""
    payload = step.get("data") or step.get("payload") or step.get("body") or None

    if not url:
        raise ValueError("No URL provided for API step")

    response = await client.request(method, url, json=payload)
    return response.status_code, response.text


def _test_run_url(run_id: str, test_data: dict) -> str:
    endpoint = test_data.get("buildaiTestRunUrl") or BUILD_AI_TEST_RUN_URL
    if endpoint:
        return str(endpoint).format(run_id=run_id).rstrip("/")

    base_url = test_data.get("buildaiApiUrl") or BUILD_AI_API_URL
    if not base_url:
        raise RuntimeError("BUILD_AI_API_URL is required for OTP human-in-the-loop runs")
    base_url = str(base_url).rstrip("/")
    if "{run_id}" in base_url:
        return base_url.format(run_id=run_id)
    return f"{base_url}/api/test-runs/{run_id}"


def _buildai_headers(test_data: dict) -> dict[str, str]:
    token = test_data.get("buildaiApiToken") or BUILD_AI_API_TOKEN
    return {"Authorization": f"Bearer {token}"} if token else {}


def _test_run_payload(response: httpx.Response) -> dict:
    payload = response.json()
    if isinstance(payload, dict):
        nested = payload.get("testRun") or payload.get("data")
        return nested if isinstance(nested, dict) else payload
    return {}


async def _set_waiting_for_otp(client: httpx.AsyncClient, run_id: str, test_data: dict) -> None:
    response = await client.patch(
        _test_run_url(run_id, test_data),
        headers=_buildai_headers(test_data),
        json={
            "status": "waiting_for_input",
            "pendingInput": {"message": "Enter OTP from email"},
        },
    )
    response.raise_for_status()


async def _wait_for_otp(client: httpx.AsyncClient, run_id: str, test_data: dict, page) -> str:
    await _set_waiting_for_otp(client, run_id, test_data)
    url = _test_run_url(run_id, test_data)
    headers = _buildai_headers(test_data)

    while True:
        await page.wait_for_timeout(2000)
        response = await client.get(url, headers=headers)
        response.raise_for_status()
        record = _test_run_payload(response)
        if record.get("status") == "running" and str(record.get("otpInput") or "").strip():
            return str(record["otpInput"]).strip()


async def _is_otp_field(loc, step: dict, description: str) -> bool:
    text = " ".join(
        str(step.get(key) or "") for key in ("action", "target_description", "description", "selector")
    )
    if re.search(r"\b(?:otp|one[- ]time[- ]pass(?:word|code)|verification code|security code)\b", text, re.I):
        return True

    try:
        attributes = await loc.evaluate(
            """el => ({
                autocomplete: el.getAttribute('autocomplete') || '',
                name: el.getAttribute('name') || '',
                id: el.id || '',
                inputmode: el.getAttribute('inputmode') || '',
                ariaLabel: el.getAttribute('aria-label') || '',
                placeholder: el.getAttribute('placeholder') || ''
            })"""
        )
    except Exception:
        return False
    attribute_text = " ".join(str(value) for value in attributes.values())
    return bool(re.search(r"\b(?:otp|one[- ]time[- ]code|verification|security)\b", attribute_text, re.I))


async def run_playwright_test(test_data: dict):
    results = []
    status = "SUCCESS"
    screenshot_b64 = None

    browser_choice = test_data.get("browser", "chromium")
    steps = test_data.get("steps", [])

    if not steps:
        return "FAILED", ["ERROR: No steps were provided in the test payload."], None

    try:
        async with async_playwright() as p:
            browser, context = await create_browser_context(p, browser_choice, test_data.get("device"))
            trace_upload_url = test_data.get("traceUploadUrl")
            trace_public_url = test_data.get("tracePublicUrl")
            tracing_enabled = bool(trace_upload_url and trace_public_url)
            if tracing_enabled:
                await context.tracing.start(screenshots=True, snapshots=True, sources=True)
            page = await context.new_page()
            await apply_playwright_stealth(page)

            async with httpx.AsyncClient(timeout=10) as api_client:
                for i, step in enumerate(steps):
                    action = (step.get("action") or "").lower().replace(" ", "_")
                    url = step.get("url") or step.get("value") or ""
                    t_desc = step.get("target_description", "")
                    value = _step_value(step, "value", "data")
                    selector = (step.get("selector") or "").strip()
                    description = step.get("description", "")
                    scope = _step_scope(page, step)

                    try:
                        if action == "navigate":
                            await page.goto(require_web_url(url), wait_until="domcontentloaded")
                            await page.wait_for_load_state("networkidle")
                            results.append(f"Step {i+1}: Navigated to {url}")

                        elif action in ("reload", "refresh"):
                            await page.reload(wait_until="domcontentloaded")
                            results.append(f"Step {i+1}: Reloaded the page")

                        elif action in ("back", "go_back"):
                            await page.go_back(wait_until="domcontentloaded")
                            results.append(f"Step {i+1}: Navigated back")

                        elif action in ("forward", "go_forward"):
                            await page.go_forward(wait_until="domcontentloaded")
                            results.append(f"Step {i+1}: Navigated forward")

                        elif action == "api_request":
                            status_code, _ = await _run_api_step(step, api_client)
                            results.append(f"Step {i+1}: API request completed with HTTP {status_code}")

                        elif action == "api_assert":
                            expected_code = None
                            expected_value = (
                                step.get("expected_value")
                                or step.get("expected_status_code")
                                or step.get("expectedStatusCode")
                                or step.get("data")
                                or 200
                            )
                            try:
                                expected_code = int(expected_value)
                            except (TypeError, ValueError):
                                expected_code = None

                            status_code, body = await _run_api_step(step, api_client)
                            if expected_code is not None:
                                if status_code == expected_code:
                                    results.append(f"Step {i+1}: API assertion passed for HTTP {status_code}")
                                else:
                                    status = "FAILED"
                                    results.append(f"Step {i+1}: API assertion failed (expected {expected_code}, got {status_code})")
                            else:
                                expected_text = str(expected_value)
                                if expected_text and expected_text.lower() in body.lower():
                                    results.append(f"Step {i+1}: API assertion passed for text '{expected_text}'")
                                else:
                                    status = "FAILED"
                                    results.append(f"Step {i+1}: API assertion failed for text '{expected_text}'")

                        elif action in ("type", "fill"):
                            clean_name = _short_name(t_desc)
                            first_word = _first_word(clean_name)

                            fuzzy_loc = (
                                scope.get_by_placeholder(clean_name, exact=False)
                                .or_(scope.get_by_placeholder(first_word, exact=False))
                                .or_(scope.get_by_role("textbox", name=clean_name, exact=False))
                                .or_(scope.get_by_label(clean_name, exact=False))
                                .or_(scope.locator(
                                    f"input[name*='{first_word}' i], input[id*='{first_word}' i], "
                                    f"input[data-test*='{first_word}' i], select[data-test*='{first_word}' i], "
                                    f"select[id*='{first_word}' i]"
                                ))
                            )

                            loc = await _action_locator(scope, selector, clean_name, fuzzy_loc)
                            await loc.wait_for(state="visible", timeout=10000)
                            tag_name = await loc.evaluate("el => el.tagName.toLowerCase()")

                            if tag_name == "select":
                                try:
                                    await loc.select_option(value, timeout=3000)
                                except Exception:
                                    await loc.click()
                                    await page.wait_for_timeout(500)
                                    await scope.locator(f"text='{value}'").first.click()
                                results.append(f"Step {i+1}: Selected '{value}' in dropdown '{clean_name}'")
                            else:
                                if await _is_otp_field(loc, step, clean_name):
                                    run_id = test_data.get("runId")
                                    if not run_id:
                                        raise RuntimeError("OTP field detected but no runId was provided")
                                    value = await _wait_for_otp(api_client, str(run_id), test_data, page)
                                    results.append(f"Step {i+1}: Received OTP input")
                                await loc.fill(str(value))
                                results.append(f"Step {i+1}: Typed input into '{clean_name or selector}'")

                            await page.wait_for_timeout(500)

                        elif action in ("select", "select_option"):
                            loc = await _locator_for(scope, selector, t_desc, role="combobox")
                            await loc.wait_for(state="visible", timeout=10000)
                            try:
                                await loc.select_option(value)
                            except Exception:
                                await loc.click()
                                await scope.get_by_text(str(value), exact=True).first.click()
                            results.append(f"Step {i+1}: Selected '{value}'")

                        elif action in ("hover", "mouse_over"):
                            loc = await _locator_for(scope, selector, t_desc)
                            await loc.wait_for(state="visible", timeout=10000)
                            await loc.hover()
                            results.append(f"Step {i+1}: Hovered over '{_short_name(t_desc)}'")

                        elif action in ("press", "key_press"):
                            loc = await _locator_for(scope, selector, t_desc) if selector or t_desc else scope.locator("body")
                            await loc.press(str(_step_value(step, "key", "value")))
                            results.append(f"Step {i+1}: Pressed '{_step_value(step, 'key', 'value')}'")

                        elif action in ("upload", "upload_file"):
                            file_path = _step_value(step, "file", "file_path", "value")
                            if not file_path:
                                raise ValueError("Upload step needs file or file_path")
                            # File inputs are often hidden behind a styled button.
                            loc = await _locator_for(scope, selector, t_desc, state="attached")
                            await loc.set_input_files(resolve_upload(file_path, test_data.get("uploadRoot")))
                            results.append(f"Step {i+1}: Uploaded file")

                        elif action in ("scroll", "scroll_to"):
                            amount = _coerce_int(_step_value(step, "amount", "value", default=600), 600)
                            if selector or t_desc:
                                loc = await _locator_for(scope, selector, t_desc)
                                await loc.scroll_into_view_if_needed()
                            else:
                                await page.mouse.wheel(0, amount)
                            results.append(f"Step {i+1}: Scrolled the page")

                        elif action == "click":
                            clean_desc = _short_name(t_desc)
                            first_word = _first_word(clean_desc)

                            fuzzy_loc = (
                                scope.get_by_role("button", name=clean_desc, exact=False)
                                .or_(scope.get_by_role("link", name=clean_desc, exact=False))
                                .or_(scope.locator(
                                    f"button[id*='{first_word}' i], input[id*='{first_word}' i], "
                                    f"button[data-test*='{first_word}' i], input[data-test*='{first_word}' i], "
                                    f"a[data-test*='{first_word}' i], a[id*='{first_word}' i], "
                                    f"input[type='submit'][value*='{first_word}' i], "
                                    f"select[data-test*='{first_word}' i], select[id*='{first_word}' i]"
                                ))
                            )

                            if description and "tab" in description.lower():
                                await _click_and_handle_new_tab(page, selector or None, clean_desc, expected_text=value or None, scope=scope)
                            else:
                                loc = await _action_locator(scope, selector, clean_desc, fuzzy_loc)
                                await loc.click()
                                await page.wait_for_load_state("networkidle")
                            results.append(f"Step {i+1}: Clicked '{clean_desc or selector}'")

                        elif action in ("toggle", "checkbox"):
                            checked = _coerce_bool(value)
                            await _set_checkbox_state(scope, selector or None, t_desc, checked=checked)
                            results.append(f"Step {i+1}: Set checkbox/toggle '{t_desc}' to {checked}")

                        elif action in ("verify_text", "assert_text", "assert"):
                            has_selector = _has_selector(selector)
                            # With a selector, the target description names the element, not its text.
                            fallback_text = _extract_quoted(description) or ("" if has_selector else t_desc)
                            expected = str(_step_value(step, "expected_value", "value", "data", default=fallback_text))

                            # Empty text matches the whole page, so never search for it.
                            if not expected and not has_selector:
                                raise ValueError("Text assertion needs expected_value, value or a selector")
                            if not expected:
                                loc = scope.locator(selector).first
                            elif has_selector:
                                loc = scope.locator(selector).filter(has_text=expected).first
                            else:
                                loc = scope.get_by_text(expected, exact=False).first

                            await loc.wait_for(state="visible", timeout=7000)
                            results.append(f"Step {i+1}: Verified '{expected or selector}' is visible")

                        elif action in ("assert_text_absent", "verify_text_absent", "assert_not_text"):
                            expected = _step_value(step, "expected_value", "value", "data", default=_extract_quoted(description) or t_desc)
                            if expected == "":
                                raise ValueError("Text absence assertion needs expected_value or value")
                            loc = scope.get_by_text(str(expected), exact=False).first
                            if await loc.count() > 0 and await loc.is_visible():
                                raise AssertionError(f"'{expected}' is still visible")
                            results.append(f"Step {i+1}: Verified '{expected}' is absent")

                        elif action in ("assert_visible", "verify_visible"):
                            loc = _assertion_locator(scope, selector, t_desc)
                            await loc.wait_for(state="visible", timeout=7000)
                            results.append(f"Step {i+1}: Verified '{t_desc or selector}' is visible")

                        elif action in ("assert_hidden", "verify_hidden"):
                            loc = _assertion_locator(scope, selector, t_desc)
                            await loc.wait_for(state="hidden", timeout=7000)
                            results.append(f"Step {i+1}: Verified '{t_desc or selector}' is hidden")

                        elif action in ("assert_url", "verify_url"):
                            expected_url = _step_value(step, "expected_url", "value", "url")
                            if expected_url not in page.url:
                                raise AssertionError(f"Expected URL containing '{expected_url}', got '{page.url}'")
                            results.append(f"Step {i+1}: Verified URL contains '{expected_url}'")

                        elif action in ("assert_title", "verify_title"):
                            expected_title = str(_step_value(step, "expected_title", "value", "data", default=t_desc))
                            actual_title = await page.title()
                            if expected_title.lower() not in actual_title.lower():
                                raise AssertionError(f"Expected title containing '{expected_title}', got '{actual_title}'")
                            results.append(f"Step {i+1}: Verified page title")

                        elif action in ("assert_value", "verify_value"):
                            expected_value = str(_step_value(step, "expected_value", "value", "data"))
                            loc = _assertion_locator(scope, selector, t_desc, role="textbox")
                            actual_value = await loc.input_value()
                            if actual_value != expected_value:
                                raise AssertionError(f"Expected value '{expected_value}', got '{actual_value}'")
                            results.append(f"Step {i+1}: Verified field value")

                        elif action in ("assert_attribute", "verify_attribute"):
                            attribute = _step_value(step, "attribute", "attribute_name", default="href")
                            expected_attribute = str(_step_value(step, "expected_value", "value", "data"))
                            loc = _assertion_locator(scope, selector, t_desc)
                            actual_attribute = await loc.get_attribute(attribute)
                            if actual_attribute != expected_attribute:
                                raise AssertionError(f"Expected {attribute}='{expected_attribute}', got '{actual_attribute}'")
                            results.append(f"Step {i+1}: Verified attribute '{attribute}'")

                        elif action in ("assert_count", "verify_count"):
                            expected_count = _coerce_int(_step_value(step, "expected_count", "expected_value", "value"))
                            if expected_count is None:
                                raise ValueError("Count assertion needs expected_count")
                            loc = scope.locator(selector) if _has_selector(selector) else scope.get_by_text(t_desc, exact=False)
                            actual_count = await loc.count()
                            if actual_count != expected_count:
                                raise AssertionError(f"Expected count {expected_count}, got {actual_count}")
                            results.append(f"Step {i+1}: Verified count is {actual_count}")

                        elif action in ("remove_from_cart", "cart_remove", "remove_cart_item"):
                            loc = await _locator_for(scope, selector, t_desc, role="button")
                            await loc.wait_for(state="visible", timeout=10000)
                            await loc.click()
                            await page.wait_for_timeout(500)
                            await _assert_cart_item_removed(scope, step)
                            results.append(f"Step {i+1}: Removed cart item '{t_desc or value}'")

                        elif action in ("assert_cart_item_removed", "cart_assert_removed", "verify_cart_removal"):
                            detail = await _assert_cart_item_removed(scope, step)
                            results.append(f"Step {i+1}: Verified {detail}")

                        elif action == "wait":
                            delay = int(value) if value and str(value).isdigit() else 3000
                            await page.wait_for_timeout(delay)
                            results.append(f"Step {i+1}: Waited for {delay}ms")

                        elif action == "screenshot":
                            screenshot_bytes = await page.screenshot(full_page=False)
                            screenshot_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
                            results.append(f"Step {i+1}: Captured mid-test screenshot")

                        elif action in ("signature", "draw", "sign"):
                            if selector and selector.lower() != ":root":
                                loc = scope.locator(selector).first
                            else:
                                loc = scope.locator("canvas").first

                            await loc.wait_for(state="visible", timeout=5000)
                            box = await loc.bounding_box()

                            if box:
                                start_x = box["x"] + (box["width"] * 0.2)
                                start_y = box["y"] + (box["height"] * 0.5)

                                await page.mouse.move(start_x, start_y)
                                await page.mouse.down()
                                await page.mouse.move(start_x + 30, start_y - 20, steps=5)
                                await page.mouse.move(start_x + 50, start_y + 30, steps=5)
                                await page.mouse.move(start_x + 80, start_y - 10, steps=5)
                                await page.mouse.up()

                                results.append(f"Step {i+1}: Drew signature on canvas")
                            else:
                                raise Exception("Could not find signature canvas on screen")

                        else:
                            status = "FAILED"
                            results.append(f"Step {i+1}: Unknown action '{action}' — skipped")

                    except PWTimeoutError as e:
                        status = "FAILED"
                        detail = _extract_timeout_detail(e)
                        results.append(f"Step {i+1}: assert ERROR: TimeoutError: {detail}")
                        break

                    except Exception as step_err:
                        status = "FAILED"
                        results.append(f"Step {i+1}: assert ERROR: {type(step_err).__name__}: {step_err}")
                        break

            await page.wait_for_timeout(1500)

            try:
                screenshot_bytes = await page.screenshot(full_page=False)
                screenshot_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
            except Exception as ss_err:
                logger.warning(f"Failed to capture screenshot: {ss_err}")

            if tracing_enabled:
                trace_path = None
                try:
                    if status == "SUCCESS":
                        await context.tracing.stop()
                    else:
                        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as trace_file:
                            trace_path = trace_file.name
                        await context.tracing.stop(path=trace_path)
                        with open(trace_path, "rb") as trace_file:
                            trace_bytes = trace_file.read()
                        async with httpx.AsyncClient(timeout=30) as upload_client:
                            upload_response = await upload_client.put(
                                trace_upload_url,
                                content=trace_bytes,
                                headers={"Content-Type": "application/zip"},
                            )
                            upload_response.raise_for_status()
                        test_data["traceUrl"] = trace_public_url
                        results.append("Playwright trace uploaded")
                except Exception as trace_error:
                    logger.warning("Playwright trace capture/upload failed (%s)", type(trace_error).__name__)
                    results.append("Playwright trace capture/upload failed")
                finally:
                    if trace_path and os.path.exists(trace_path):
                        os.unlink(trace_path)

            await browser.close()

    except Exception as e:
        logger.exception("Playwright test failed")
        status = "ERROR"
        results.append(f"Fatal error: {str(e)}")

    return status, results, screenshot_b64