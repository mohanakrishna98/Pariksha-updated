import re
import base64
from playwright.async_api import async_playwright, TimeoutError as PWTimeoutError
from utils.browser import create_browser_context, apply_playwright_stealth
from config import logger


def _extract_quoted(text: str) -> str:
    """Pull the first quoted substring out of a description like
    "Verify that the page contains 'Products'" -> "Products" """
    if not text:
        return ""
    match = re.search(r"'([^']+)'", text) or re.search(r'"([^"]+)"', text)
    return match.group(1) if match else ""


def _short_name(desc: str, strip_words=None) -> str:
    """Reduce a verbose target description (e.g. 'Username Input Field')
    down to a clean, human-readable short name (e.g. 'username')."""
    strip_words = strip_words or [
        " input field", " text box", " textbox", " field", " box", " input", " button"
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
    """Playwright's TimeoutError message is multi-line and verbose.
    Pull out just the 'waiting for locator(...) to be visible' line if present."""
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

    try:
        async with async_playwright() as p:
            browser, context = await create_browser_context(p, browser_choice)
            page = await context.new_page()
            await apply_playwright_stealth(page)

            for i, step in enumerate(steps):
                action = (step.get("action") or "").lower().replace(" ", "_")
                # Some UIs store the navigate URL under "value" rather than "url"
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

                    # --- TYPE / FILL ---
                    # elif action in ("type", "fill"):
                    #     clean_name = _short_name(t_desc)
                    #     first_word = _first_word(clean_name)

                    #     if selector and selector.lower() != ":root":
                    #         loc = page.locator(selector).first
                    #     else:
                    #         loc = (
                    #             page.get_by_placeholder(clean_name, exact=False)
                    #             .or_(page.get_by_placeholder(first_word, exact=False))
                    #             .or_(page.get_by_role("textbox", name=clean_name, exact=False))
                    #             .or_(page.get_by_label(clean_name, exact=False))
                    #             .or_(page.locator(
                    #                 f"input[name*='{first_word}' i], input[id*='{first_word}' i], "
                    #                 f"input[data-test*='{first_word}' i]"
                    #             ))
                    #         ).first

                    #     await loc.fill(value)
                    #     await page.wait_for_timeout(500)  # Brief pause to let UI react
                    #     results.append(f"Step {i+1}: Typed '{value}' into {clean_name}")
                    elif action in ("type", "fill"):
                        clean_name = _short_name(t_desc)
                        first_word = _first_word(clean_name)
                        
                        if selector and selector.lower() != ":root":
                            loc = page.locator(selector).first
                        else:
                            loc = (
                                page.get_by_placeholder(clean_name, exact=False)
                                .or_(page.get_by_placeholder(first_word, exact=False))
                                .or_(page.get_by_role("textbox", name=clean_name, exact=False))
                                .or_(page.get_by_label(clean_name, exact=False))
                                .or_(page.locator(
                                    f"input[name*='{first_word}' i], input[id*='{first_word}' i], "
                                    f"input[data-test*='{first_word}' i], select[data-test*='{first_word}' i], "
                                    f"select[id*='{first_word}' i]"
                                ))
                            ).first
                            
                        await loc.wait_for(state="visible", timeout=10000)

                        tag_name = await loc.evaluate("el => el.tagName.toLowerCase()")
                        
                        if tag_name == "select":
                            # Strategy: Try direct selection first
                            try:
                                await loc.select_option(value)
                            except:
                                # Fallback: Click to open, then click the option text
                                await loc.click()
                                await page.get_by_role("option", name=value, exact=False).first.click()
                            results.append(f"Step {i+1}: Selected '{value}' in dropdown '{clean_name}'")
                        else:
                            await loc.fill(value)
                            results.append(f"Step {i+1}: Typed '{value}' into '{clean_name}'")
                            
                        await page.wait_for_timeout(500)  # Brief pause to let UI react

                    # --- CLICK ---
                    elif action == "click":
                        clean_desc = _short_name(t_desc)
                        first_word = _first_word(clean_desc)

                        if selector and selector.lower() != ":root":
                            loc = page.locator(selector).first
                        else:
                            loc = (
                                page.get_by_role("button", name=clean_desc, exact=False)
                                .or_(page.get_by_text(clean_desc, exact=False))
                                .or_(page.locator(
                                    f"button[id*='{first_word}' i], input[id*='{first_word}' i], "
                                    f"[data-test*='{first_word}' i], input[type='submit'][value*='{first_word}' i]"
                                ))
                            ).first

                        await loc.click()
                        await page.wait_for_load_state("networkidle")
                        results.append(f"Step {i+1}: Clicked '{clean_desc}'")

                    # --- VERIFY TEXT / ASSERT ---
                    elif action in ("verify_text", "assert_text"):
                        expected = value or _extract_quoted(description) or t_desc
                        if selector and selector.lower() != ":root":
                            loc = page.locator(selector).first
                        else:
                            loc = page.get_by_text(expected, exact=False).first

                        await loc.wait_for(state="visible", timeout=5000)
                        results.append(f"Step {i+1}: Verified '{expected}' is visible")

                    else:
                        status = "FAILED"
                        results.append(f"Step {i+1}: Unknown action '{action}' — skipped")

                except PWTimeoutError as e:
                    status = "FAILED"
                    detail = _extract_timeout_detail(e)
                    results.append(f"Step {i+1}: assert ERROR: TimeoutError: {detail}")
                    break  # Stop executing further steps once one fails

                except Exception as step_err:
                    status = "FAILED"
                    results.append(f"Step {i+1}: assert ERROR: {type(step_err).__name__}: {step_err}")
                    break

            await page.wait_for_timeout(1000)  # Brief pause to ensure UI settles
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