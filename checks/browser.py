"""Exercise all eight comparison views with no API or remote assets."""

from pathlib import Path
from playwright.sync_api import expect, sync_playwright

url = (Path(__file__).resolve().parents[1] / "docs" / "index.html").as_uri()
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome")
    for width, height in [(1440, 960), (390, 844)]:
        page = browser.new_page(viewport={"width": width, "height": height})
        failures = []
        page.on("pageerror", lambda err: failures.append(str(err)))
        page.goto(url)
        expect(page.locator("#net")).to_have_text("+$91.125")
        page.get_by_role("button", name="Team transfer").click()
        expect(page.locator("#details")).to_contain_text("$400.00 moved from Data to Analytics")
        page.get_by_role("button", name="Teams", exact=True).click()
        page.locator("#rows button").filter(has_text="Data").click()
        expect(page.locator("#details")).to_contain_text("−$354.625")
        for day, expected in [(5, "+$125.50"), (8, "+$91.125"), (10, "Pending review"), (12, "+$119.375")]:
            page.get_by_role("button", name=f"Dec {day}", exact=True).click()
            expect(page.locator("#net")).to_have_text(expected)
            for name in ("Teams", "Lines"):
                page.get_by_role("button", name=name, exact=True).click()
                if day == 10 and name == "Lines":
                    expect(page.locator("#details")).to_contain_text("not a saving")
                for row in page.locator("#rows button").all():
                    row.click()
                    expect(row).to_have_attribute("aria-pressed", "true")
                    expect(page.locator("#details")).not_to_be_empty()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator("#after")).to_have_text("$2,279.625")
        assert not failures, failures
        print(f"All four cutoffs and both breakdowns passed at {width}px")
        page.close()
    browser.close()
