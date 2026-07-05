from playwright_stealth import stealth_async
from config import logger

async def apply_playwright_stealth(page):
    """Safely applies stealth modifications to bypass bot detection."""
    try:
        # await playwright_stealth_func(page)
        await stealth_async(page)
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