import base64
from playwright.async_api import async_playwright
from utils.browser import create_browser_context, apply_playwright_stealth
from config import logger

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
                action = step.get("action", "").lower()
                url = step.get("url", "")
                t_desc = step.get("target_description", "")
                value = step.get("value", "")
                selector = step.get("selector", "")
                
                try:
                    # --- NAVIGATE ---
                    if action == "navigate":
                        await page.goto(url, wait_until="domcontentloaded")
                        await page.wait_for_load_state("networkidle")
                        results.append(f"Step {i+1}: Navigated to {url}")
                        
                    # --- TYPE / FILL ---
                    elif action in ("type", "fill"):
                        # Aggressively strip out fluff words the AI might add
                        clean_name = t_desc.lower()
                        for word in [" input field", " text box", " textbox", " field", " box", " input"]:
                            clean_name = clean_name.replace(word, "")
                        clean_name = clean_name.strip()
                        
                        # Grab just the core word (e.g., "username")
                        first_word = clean_name.split()[0] if clean_name.split() else clean_name
                        
                        loc = (
                            page.get_by_placeholder(clean_name, exact=False)
                            .or_(page.get_by_placeholder(first_word, exact=False))
                            .or_(page.get_by_role("textbox", name=clean_name, exact=False))
                            .or_(page.get_by_label(clean_name, exact=False))
                            .or_(page.locator(f"input[name*='{first_word}' i], input[id*='{first_word}' i], input[data-test*='{first_word}' i]"))
                        ).first
                        
                        await loc.fill(value)
                        await page.wait_for_timeout(500) # Brief pause to let UI react
                        results.append(f"Step {i+1}: Typed '{value}' into {t_desc}")
                        
                    # --- CLICK ---
                    elif action == "click":
                        if selector and selector != ":root":
                            loc = page.locator(selector).first
                        else:
                            clean_desc = t_desc.lower().replace(" button", "").strip()
                            first_word = clean_desc.split()[0] if clean_desc.split() else clean_desc
                            
                            loc = (
                                page.get_by_role("button", name=clean_desc, exact=False)
                                .or_(page.get_by_text(clean_desc, exact=False))
                                .or_(page.locator(f"button[id*='{first_word}' i], input[id*='{first_word}' i], [data-test*='{first_word}' i], input[type='submit'][value*='{first_word}' i]"))
                            ).first
                        
                        await loc.click()
                        await page.wait_for_load_state("networkidle")
                        results.append(f"Step {i+1}: Clicked '{t_desc}'")
                        
                except Exception as step_err:
                    status = "FAILED"
                    results.append(f"Step {i+1}: {action} ERROR: {str(step_err)}")
                    break # Stop executing further steps if one fails
            await page.wait_for_timeout(3000) # Final pause to ensure all actions complete
            # Take screenshot at the end of the test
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