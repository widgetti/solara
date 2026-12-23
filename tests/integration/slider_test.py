import datetime as dt

import pytest
from playwright.sync_api import Page, expect

import solara


@pytest.mark.parametrize("timezone", ["America/Los_Angeles", "UTC", "Asia/Tokyo"])
def test_slider_date_does_not_depend_on_browser_timezone(solara_test, page_session: Page, timezone: str):
    cdp = page_session.context.new_cdp_session(page_session)
    cdp.send("Emulation.setTimezoneOverride", {"timezoneId": timezone})
    try:
        solara.display(solara.SliderDate("date", value=dt.date(2024, 3, 1), min=dt.date(2024, 1, 1)))
        expect(page_session.locator(".solara-realvalue")).to_have_text("2024-Mar-1")
    finally:
        cdp.send("Emulation.setTimezoneOverride", {"timezoneId": ""})
        cdp.detach()
