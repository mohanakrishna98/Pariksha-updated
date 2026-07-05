import base64
from playwright.async_api import async_playwright
from utils.browser import create_browser_context, apply_playwright_stealth
from services.ai_vision import analyze_ui_ux_with_ai
from config import logger

async def run_playwright_test(test_data: dict) -> tuple[str, list[str], str | None]:
    """Handles all front-end UI navigation, typing, clicking, and Visual AI Assessments."""
    results         = []
    screenshot_b64  = None
    status          = "SUCCESS"

    browser_choice  = test_data.get("browser",      "chromium").lower()
    test_type       = test_data.get("test_type",     "regression").lower()
    ai_provider     = test_data.get("ai_provider",   "openai").lower()

    test_payload = (
        test_data["testCase"]
        if isinstance(test_data.get("testCase"), dict)
        else test_data
    )
    steps = test_payload.get("steps", [])

    async with async_playwright() as p:
        browser, context = await create_browser_context(p, browser_choice)
        page = await context.new_page()
        await apply_playwright_stealth(page)

        try:
            for i, step in enumerate(steps):
                action  = step.get("action", "").lower()
                t_desc  = step.get("target_description", "Element")
                value   = step.get("data") or step.get("expected_value") or step.get("value", "")
                url     = step.get("url") or value

                if action == "navigate":
                    await page.goto(url, wait_until="domcontentloaded")
                    await page.wait_for_load_state("networkidle")
                    results.append(f"Step {i+1}: Navigated to {url}")

                elif action in ("type", "fill"):
                    clean_name = t_desc.lower().replace(" box", "").strip()
                    loc = (
                        page.get_by_role("searchbox", name=clean_name, exact=False)
                        .or_(page.get_by_role("textbox",   name=clean_name, exact=False))
                        .or_(page.get_by_role("combobox",  name=clean_name, exact=False))
                        .first
                    )
                    if await loc.count() == 0:
                        loc = page.locator(
                            f"input[name*='{clean_name}'], input[id*='{clean_name}']"
                        ).first

                    await loc.fill(value)
                    await page.keyboard.press("Enter")
                    await page.wait_for_load_state("networkidle")
                    results.append(f"Step {i+1}: Typed '{value}' into {t_desc}")

                elif action == "click":
                    selector = step.get("selector", "")
                    if selector and selector != ":root":
                        loc = page.locator(selector)
                    else:
                        loc = (
                            page.get_by_role("button", name=t_desc, exact=False)
                            .or_(page.get_by_text(t_desc, exact=False))
                            .first
                        )
                    await loc.click()
                    await page.wait_for_load_state("networkidle")
                    results.append(f"Step {i+1}: Clicked '{t_desc}'")

                elif action == "sign":
                    canvas = page.locator("canvas").first
                    if await canvas.count() > 0:
                        box = await canvas.bounding_box()
                        if box:
                            cx, cy, w, h = box["x"], box["y"], box["width"], box["height"]
                            await page.mouse.move(cx + 20,       cy + 20)
                            await page.mouse.down()
                            await page.mouse.move(cx + w / 2,    cy + h - 20)
                            await page.mouse.move(cx + w - 20,   cy + 20)
                            await page.mouse.up()
                            results.append(f"Step {i+1}: Signature applied to {t_desc}")
                        else:
                            raise RuntimeError(f"Signature canvas for '{t_desc}' has no visible bounding box.")
                    else:
                        raise RuntimeError(f"No <canvas> element found for signature: '{t_desc}'")

                elif action == "verify":
                    content = await page.content()
                    if value.lower() in content.lower():
                        results.append(f"Step {i+1}: Verified '{value}' is present.")
                    else:
                        raise AssertionError(f"Verification FAILED: '{value}' not found on page.")

                else:
                    logger.warning("Step %d: Unknown action '%s' — skipped.", i + 1, action)
                    results.append(f"Step {i+1}: Unknown action '{action}' — skipped.")

            # --- SCREENSHOT & UI/UX ASSESSMENT ---
            try:
                screenshot_bytes = await page.screenshot(full_page=False, timeout=8000)
                screenshot_b64   = base64.b64encode(screenshot_bytes).decode("utf-8")
            except Exception as e:
                logger.warning("Screenshot failed (non-fatal): %s", e)

            if test_type == "ui_ux_assessment" and screenshot_b64:
                results.append(f"--- Initiating UI/UX Assessment via {ai_provider.upper()} ---")
                vision_insight = await analyze_ui_ux_with_ai(screenshot_b64, provider_choice=ai_provider)
                results.append(f"UI/UX Feedback:\n{vision_insight}")

        except Exception as e:
            status = "FAILED"
            results.append(f"ERROR: {e}")
            logger.exception("Playwright test failed")
        finally:
            await browser.close()

    return status, results, screenshot_b64