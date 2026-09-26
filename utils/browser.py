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


async def create_browser_context(playwright_instance, browser_choice: str | None = "chromium", device_name: str | None = None):
    """Create a desktop or emulated-device browser context."""
    browser_map = {
        "chromium": playwright_instance.chromium,
        "chrome": playwright_instance.chromium,
        "chrome (desktop)": playwright_instance.chromium,
        "firefox":  playwright_instance.firefox,
        "webkit":   playwright_instance.webkit,
        "safari":   playwright_instance.webkit,
    }
    devices = getattr(playwright_instance, "devices", {})
    device = None
    if device_name:
        device = devices.get(device_name)
        if device is None:
            device = next(
                (descriptor for name, descriptor in devices.items() if name.casefold() == device_name.casefold()),
                None,
            )
        if device is None:
            raise ValueError(f"Unknown Playwright device descriptor: {device_name}")

    choice = (browser_choice or "").strip().lower()
    if device and not choice:
        choice = str(device.get("default_browser_type") or device.get("defaultBrowserType") or "chromium").lower()
    engine = browser_map.get(choice, playwright_instance.chromium)

    launch_options = {"headless": True}
    if engine is playwright_instance.chromium:
        launch_options["args"] = ["--no-sandbox", "--disable-dev-shm-usage"]
    browser = await engine.launch(**launch_options)

    if device:
        context_options = {
            key: value
            for key, value in device.items()
            if key not in {"default_browser_type", "defaultBrowserType"}
        }
        context = await browser.new_context(**context_options)
    else:
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 720},
        )
    return browser, context