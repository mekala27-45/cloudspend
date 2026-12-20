"""Exercise all eight comparison views with no API or remote assets."""

from itertools import product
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
        page.get_by_role("link", name="Check a budget").click()
        expect(page.locator("#min")).to_have_text("$2,271.375")
        expect(page.locator("#max")).to_have_text("$2,286.375")
        expect(page.locator("#context")).to_contain_text("November bill still open")
        for value, state in [("2271.374999", "over"), ("2271.375", "depends"),
                             ("2286.374999", "depends"), ("2286.375", "within")]:
            page.fill("#cap", value)
            expect(page.locator("#outcome")).to_have_attribute("data-state", state)
        for value in ["", "NaN", "-5", "0.0000001", "9223372036854.775808"]:
            page.fill("#cap", value)
            expect(page.locator("#invalid")).to_be_visible()
            expect(page.locator("#result")).to_be_hidden()
        page.fill("#cap", "9223372036854.775807")
        expect(page.locator("#capLabel")).to_have_text("Cap $9,223,372,036,854.775807")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.select_option("#scenario", "resolved")
        expect(page.locator("#min")).to_have_text("$2,279.625")
        expect(page.locator("#title")).to_have_text("$0.375 to spare")
        expect(page.locator("#lines select")).to_have_count(0)

        page.select_option("#scenario", "stress")
        expect(page.locator("#lines select")).to_have_count(4)
        page.get_by_role("button", name="Try over budget").click()
        expect(page.locator("#outcome")).to_have_attribute("data-state", "over")
        expect(page.locator("#min")).to_have_text("$2,411.375")
        expect(page.locator("#context")).to_contain_text("2 of 4")
        page.locator("#clear").click()
        page.get_by_role("button", name="Try within budget").click()
        expect(page.locator("#max")).to_have_text("$2,326.375")
        expect(page.locator("#context")).to_contain_text("1 of 4")
        page.locator("#reset").click()
        # Independent amounts in thousandths of a dollar for all 3^4 partial choices.
        alternatives = [(100000, 0), (-80000, -20000), (230000, 245000), (60000, 60000)]
        for choices in product(("", "0", "1"), repeat=4):
            options = []
            for i, choice in enumerate(choices):
                page.select_option(f"#line-{i}", choice)
                options.append(alternatives[i] if choice == "" else [alternatives[i][int(choice)]])
            totals = [2041375 + sum(values) for values in product(*options)]
            low, high = min(totals), max(totals)
            status = "within" if high <= 2360000 else "over" if low > 2360000 else "depends"
            expect(page.locator("#outcome")).to_have_attribute("data-state", status)
            for selector, n in [("#min", low), ("#max", high)]:
                expect(page.locator(selector)).to_have_text(f"${n // 1000:,}.{n % 1000:03d}")
        page.select_option("#team", "data")
        expect(page.locator("#min")).to_have_text("−$34.625")
        expect(page.locator("#max")).to_have_text("$125.375")
        page.select_option("#team", "ml")
        expect(page.locator("#min")).to_have_text("$230.00")
        expect(page.locator("#max")).to_have_text("$305.00")
        page.select_option("#line-0", "0")
        expect(page.locator("#max")).to_have_text("$245.00")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not failures, failures
        print(f"Budget limits, both examples, 81 partial assignments and team views passed at {width}px")
        page.close()
    browser.close()
