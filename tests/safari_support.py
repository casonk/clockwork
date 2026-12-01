"""Drive a page in Safari for the player tests, through one small interface.

``CLOCKWORK_SAFARI_TARGET`` picks the browser:

``webkit``
    Playwright's WebKit build with the Desktop Safari profile. Runs on Linux, in the container
    named by ``CLOCKWORK_WEBKIT_WS`` or from a local Playwright install. It shares Safari's
    engine, not Apple's video controls or menus.
``safari``
    Desktop Safari through ``safaridriver`` (macOS).
``ios-simulator``
    Safari on a simulated iPad through a running Appium server (macOS with Xcode).
    ``CLOCKWORK_APPIUM_URL`` and ``CLOCKWORK_SIM_UDID`` select the server and the device.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

TARGETS = ("webkit", "safari", "ios-simulator")
CLICK_ATTEMPTS = 4
# Appium errors raised while it is still locating the element, before it taps it.
_UNTAPPED = ("stale element", "does not exist in cache", "calibration overlay has not observed")


class WaitTimeout(Exception):
    """The page never reached the expected state (distinct from a failed assertion)."""


class Page:
    """What the tests need from a browser. Scripts are JavaScript arrow functions."""

    def open(self, url: str) -> None:
        raise NotImplementedError

    def js(self, function: str):
        raise NotImplementedError

    def click(self, selector: str) -> None:
        """A real user gesture: Safari only grants fullscreen to one."""
        raise NotImplementedError

    def screenshot(self, path: Path) -> None:
        raise NotImplementedError

    def wait(self, function: str, timeout: float = 20.0):
        deadline = time.monotonic() + timeout
        while True:
            value = self.js(function)
            if value:
                return value
            if time.monotonic() > deadline:
                raise WaitTimeout(f"timed out after {timeout:.0f} s waiting for {function}")
            time.sleep(0.2)


class PlaywrightPage(Page):
    def __init__(self, page):
        self.page = page

    def open(self, url):
        self.page.goto(url)

    def js(self, function):
        return self.page.evaluate(function)

    def click(self, selector):
        self.page.click(selector)

    def screenshot(self, path):
        self.page.screenshot(path=str(path))


class WebDriverPage(Page):
    def __init__(self, driver):
        self.driver = driver

    def open(self, url):
        self.driver.get(url)

    def js(self, function):
        return self.driver.execute_script(f"return ({function})();")

    def click(self, selector):
        """Click, finding the element again if the system lost it before tapping.

        On a simulator that is still settling, Appium's native tap can fail to hold on to the
        element. Only those failures are retried, so a delivered tap is never repeated.
        """
        for attempt in range(1, CLICK_ATTEMPTS + 1):
            try:
                self.driver.find_element("css selector", selector).click()
                return
            except Exception as error:  # selenium is imported only for the targets that need it
                message = str(error).lower()
                if attempt == CLICK_ATTEMPTS or not any(sign in message for sign in _UNTAPPED):
                    raise
                print(f"retrying the click on {selector} (attempt {attempt}): {message[:120]}")
                time.sleep(2)

    def screenshot(self, path):
        self.driver.save_screenshot(str(path))


@contextmanager
def _webkit():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        endpoint = os.environ.get("CLOCKWORK_WEBKIT_WS", "").strip()
        browser = playwright.webkit.connect(endpoint) if endpoint else playwright.webkit.launch()
        device = dict(playwright.devices["Desktop Safari"])
        device.pop("default_browser_type", None)
        context = browser.new_context(**device)
        try:
            yield PlaywrightPage(context.new_page())
        finally:
            context.close()
            browser.close()


@contextmanager
def _safari():
    from selenium import webdriver

    driver = webdriver.Safari()
    try:
        driver.set_window_size(1400, 900)
        yield WebDriverPage(driver)
    finally:
        driver.quit()


@contextmanager
def _ios_simulator():
    from appium import webdriver
    from appium.options.ios import XCUITestOptions

    capabilities = {
        "platformName": "iOS",
        "browserName": "Safari",
        "appium:automationName": "XCUITest",
        # Tap through the system instead of synthesising a click: fullscreen needs a real gesture.
        "appium:nativeWebTap": True,
        "appium:newCommandTimeout": 300,
        # The first run on a machine builds WebDriverAgent, which takes minutes.
        "appium:wdaLaunchTimeout": 600_000,
        "appium:wdaConnectionTimeout": 600_000,
        # A loaded runner can outlast the defaults: 120 s to finish booting the simulator, and
        # 5 s to report Safari's web view.
        "appium:simulatorStartupTimeout": 600_000,
        "appium:webviewConnectTimeout": 60_000,
    }
    udid = os.environ.get("CLOCKWORK_SIM_UDID", "").strip()
    if udid:
        capabilities["appium:udid"] = udid
    else:
        capabilities["appium:deviceName"] = "iPad Pro 11-inch (M4)"
    driver = webdriver.Remote(
        os.environ.get("CLOCKWORK_APPIUM_URL", "http://127.0.0.1:4723"),
        options=XCUITestOptions().load_capabilities(capabilities),
    )
    try:
        yield WebDriverPage(driver)
    finally:
        driver.quit()


def open_page(target: str):
    """A context manager yielding a :class:`Page` for *target*."""
    openers = {"webkit": _webkit, "safari": _safari, "ios-simulator": _ios_simulator}
    if target not in openers:
        raise ValueError(f"CLOCKWORK_SAFARI_TARGET must be one of {', '.join(TARGETS)}")
    return openers[target]()
