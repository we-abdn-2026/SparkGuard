"""Shared browser launch modes for the isolated UI suites."""

BROWSERS = ('chrome', 'chromium', 'firefox', 'chromium-single-process')


def launch_browser(playwright, browser='chrome'):
    if browser == 'firefox':
        return playwright.firefox.launch(headless=True)
    if browser == 'chromium-single-process':
        # Restricted macOS runners cannot register a child-process Mach service.
        # This is an explicit test-only mode; normal browser launches are unchanged.
        return playwright.chromium.launch(headless=True, args=[
            '--single-process', '--in-process-gpu', '--disable-gpu'])
    return playwright.chromium.launch(channel=None if browser == 'chromium' else browser,
                                     headless=True)
