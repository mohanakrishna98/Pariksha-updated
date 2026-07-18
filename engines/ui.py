import re
import base64
from playwright.async_api import async_playwright, TimeoutError as PWTimeoutError
from utils.browser import create_browser_context, apply_playwright_stealth
from config import logger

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
            browser, context = await create_browser_context(p, browser_choice)
            page = await context.new_page()
            await apply_playwright_stealth(page)

            for i, step in enumerate(steps):
                action = (step.get("action") or "").lower().replace(" ", "_")
                url = step.get("url") or step.get("value") or ""
                t_desc = step.get("target_description", "")
                value = step.get("value", "")
                selector = (step.get("selector") or "").strip()
                description = step.get("description", "")

                try:
                    # --- NAVIGATE ---
                    if action == "navigate":
                        await page.goto(url, wait_until="domcontentloaded")
                        await page.wait_for_load_state("networkidle")
                        results.append(f"Step {i+1}: Navigated to {url}")

                    # --- TYPE / FILL / SELECT ---
                    elif action in ("type", "fill"):
                        clean_name = _short_name(t_desc)
                        first_word = _first_word(clean_name)
                        
                        # 1. Build our human-like fuzzy locators
                        fuzzy_loc = (
                            page.get_by_placeholder(clean_name, exact=False)
                            .or_(page.get_by_placeholder(first_word, exact=False))
                            .or_(page.get_by_role("textbox", name=clean_name, exact=False))
                            .or_(page.get_by_label(clean_name, exact=False))
                            .or_(page.locator(
                                f"input[name*='{first_word}' i], input[id*='{first_word}' i], "
                                f"input[data-test*='{first_word}' i], select[data-test*='{first_word}' i], "
                                f"select[id*='{first_word}' i]"
                            ))
                        )

                        # 2. Combine the AI's selector with our human fuzzy logic
                        if selector and selector.lower() != ":root":
                            loc = page.locator(selector).or_(fuzzy_loc).first
                        else:
                            loc = fuzzy_loc.first
                            
                        await loc.wait_for(state="visible", timeout=10000)

                        tag_name = await loc.evaluate("el => el.tagName.toLowerCase()")
                        
                        if tag_name == "select":
                            # Human behavior: Try to select directly, if it fails, click to open it and click the text
                            try:
                                await loc.select_option(value, timeout=3000)
                            except:
                                await loc.click()
                                await page.wait_for_timeout(500)
                                await page.locator(f"text='{value}'").first.click()
                            results.append(f"Step {i+1}: Selected '{value}' in dropdown '{clean_name}'")
                        else:
                            await loc.fill(value)
                            results.append(f"Step {i+1}: Typed '{value}' into '{clean_name}'")
                            
                        await page.wait_for_timeout(500)

                    # --- CLICK ---
                    elif action == "click":
                        clean_desc = _short_name(t_desc)
                        first_word = _first_word(clean_desc)

                        # 1. Build our human-like fuzzy locators (STRICT TARGETING)
                        # We force Playwright to only look at actual clickable elements
                        # to prevent it from accidentally clicking giant wrapper divs!
                        fuzzy_loc = (
                            page.get_by_role("button", name=clean_desc, exact=False)
                            .or_(page.get_by_role("link", name=clean_desc, exact=False))
                            .or_(page.locator(
                                f"button[id*='{first_word}' i], input[id*='{first_word}' i], "
                                f"button[data-test*='{first_word}' i], input[data-test*='{first_word}' i], "
                                f"a[data-test*='{first_word}' i], a[id*='{first_word}' i], "
                                f"input[type='submit'][value*='{first_word}' i], "
                                f"select[data-test*='{first_word}' i], select[id*='{first_word}' i]"
                            ))
                        )

                        # 2. Combine the AI's selector with our human fuzzy logic
                        if selector and selector.lower() != ":root":
                            loc = page.locator(selector).or_(fuzzy_loc).first
                        else:
                            loc = fuzzy_loc.first

                        await loc.click()
                        await page.wait_for_load_state("networkidle")
                        results.append(f"Step {i+1}: Clicked '{clean_desc}'")

                    # --- VERIFY TEXT / ASSERT ---
                    elif action in ("verify_text", "assert_text", "assert"):
                        expected = value or _extract_quoted(description) or t_desc
                        
                        fuzzy_loc = page.get_by_text(expected, exact=False)
                        
                        if selector and selector.lower() != ":root":
                            loc = page.locator(selector).or_(fuzzy_loc).first
                        else:
                            loc = fuzzy_loc.first

                        await loc.wait_for(state="visible", timeout=7000)
                        results.append(f"Step {i+1}: Verified '{expected}' is visible")

                    # --- WAIT ---
                    elif action == "wait":
                        # Convert value to milliseconds, default to 3000ms (3 seconds) if empty
                        delay = int(value) if value and str(value).isdigit() else 3000
                        await page.wait_for_timeout(delay)
                        results.append(f"Step {i+1}: Waited for {delay}ms")

                    # --- SCREENSHOT ---
                    elif action == "screenshot":
                        # Capture a mid-test screenshot (will update the final returned image)
                        screenshot_bytes = await page.screenshot(full_page=False)
                        screenshot_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
                        results.append(f"Step {i+1}: Captured mid-test screenshot")

                    # --- SIGNATURE / DRAW ---
                    elif action in ("signature", "draw", "sign"):
                        # Find the canvas element
                        if selector and selector.lower() != ":root":
                            loc = page.locator(selector).first
                        else:
                            loc = page.locator("canvas").first
                            
                        await loc.wait_for(state="visible", timeout=5000)
                        
                        # Get the exact X/Y coordinates and size of the canvas on the screen
                        box = await loc.bounding_box()
                        
                        if box:
                            # Simulate a human drawing a zig-zag signature using the virtual mouse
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

            await browser.close()

    except Exception as e:
        logger.exception("Playwright test failed")
        status = "ERROR"
        results.append(f"Fatal error: {str(e)}")

    return status, results, screenshot_b64