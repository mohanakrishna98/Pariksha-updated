from config import logger

async def apply_playwright_stealth(page):
    """Safely applies stealth modifications to bypass bot detection."""
    try:
        # We import it INSIDE the function so it doesn't crash the server on startup
        import playwright_stealth
        
        # Dynamically check which version of stealth is installed
        if hasattr(playwright_stealth, 'stealth_async'):
            await playwright_stealth.stealth_async(page)
        elif hasattr(playwright_stealth, 'stealth') and callable(playwright_stealth.stealth):
            await playwright_stealth.stealth(page)
        else:
            logger.warning("Stealth function not callable in this package version.")
    except Exception as e:
        logger.warning("Stealth injection failed (non-fatal): %s", e)


async def create_browser_context(playwright_instance, browser_choice: str = "chromium"):
    """Factory to generate standard browser contexts."""
    browser_map = {
        "chromium": playwright_instance.chromium,
        "firefox":  playwright_instance.firefox,
        "webkit":   playwright_instance.webkit,
    }
    engine = browser_map.get(browser_choice, playwright_instance.chromium)
    
    browser = await engine.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage"]
    )
    
    context = await browser.new_context(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        viewport={"width": 1280, "height": 720},
    )
    return browser, context