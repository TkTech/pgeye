# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright==1.64.0"]
# ///
"""Capture the homepage's portal views against the isolated Storefront demo."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import Page, expect, sync_playwright

IMAGES = Path(__file__).resolve().parents[1] / "apps/marketing/static/marketing/images"
VIEWS = (
    ("overview", "overview?last=180", r"of 200 allowed"),
    ("compare", "queries?last=60&cmp=prev", r"customer_id"),
    ("queries", "queries?last=180", r"customer_id"),
    ("query-lab", "planner?db=storefront", r"Query Lab"),
    ("advisor", "advisor", r"orders_legacy_id_seq"),
    ("backends", "backends?last=180", r"checkout-api"),
    ("locks", "locks?last=1440", r"idle in transaction"),
    ("tables", "tables?database=storefront&last=1440", r"order_items"),
    ("indexes", "indexes?last=1440", r"orders_customer_id_idx"),
    ("vacuum", "vacuum?last=1440", r"orders"),
    ("io", "io?last=180", r"client backend"),
    ("replication", "replication?last=180", r"standby_west"),
)
CHARTED = {"overview", "compare", "queries", "backends", "locks", "io", "replication"}

ORDER_ITEMS_SQL = """SELECT o.id, i.sku, i.quantity
FROM orders AS o
JOIN order_items AS i ON i.order_id = o.id
WHERE o.customer_id = $1
ORDER BY o.placed_at DESC
LIMIT 10"""


def capture(page: Page, root: str, output: Path) -> None:
    """Capture each demo view in both themes after its expected data appears."""
    page.goto(f"{root}/app/login")
    page.get_by_label("Email", exact=True).fill("operator@storefront.example")
    page.get_by_role("button", name="Continue", exact=True).click()
    page.get_by_label("Password", exact=True).fill(os.environ["PGEYE_DEMO_PASSWORD"])
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.wait_for_url("**/overview")
    target_url = page.url.rsplit("/", 1)[0]
    main = page.locator("main")
    for name, route, evidence in VIEWS:
        # Query Lab has the SQL and catalog inputs above the plan. Show both in one frame.
        page.set_viewport_size({"width": 1440, "height": 2050 if name == "query-lab" else 900})
        page.goto(f"{target_url}/{route}")
        expect(main).to_contain_text(re.compile(evidence, re.I), timeout=30_000)
        if name in CHARTED:
            main.locator(".uplot canvas").first.wait_for()
        if name == "compare":
            expect(main.locator(".uplot").nth(1)).to_be_visible()
        if name == "tables":
            main.locator(".recharts-surface").first.wait_for()
        if name == "query-lab":
            main.get_by_role("textbox", name="SQL query").fill(ORDER_ITEMS_SQL)
            main.get_by_role("button", name="Build baseline").click()
            main.get_by_role("button", name=re.compile(r"^Sort ")).click(timeout=60_000)
            expect(main.locator(".pg-plan-source [data-matched=true]")).to_contain_text("ORDER BY")
            main.get_by_text("Operation details", exact=True).click()
            main.get_by_role("button", name="Zoom in").dblclick()
        page.wait_for_load_state("networkidle")
        expect(main.get_by_role("alert")).to_have_count(0)
        if name == "io":
            expect(main.locator(".alert-warning")).to_have_count(0)
        for theme in ("light", "dark"):
            if page.locator("html").get_attribute("data-bs-theme") != theme:
                page.get_by_role("button", name=f"Switch to {theme} theme").click()
            expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
            if name == "query-lab":
                main.evaluate("el => el.scrollTop = 0")
                expect(
                    main.get_by_role("heading", name="Query Lab Beta", exact=True)
                ).to_be_in_viewport(ratio=1)
                expect(
                    main.get_by_role("button", name=re.compile("^Index Scan ")).last
                ).to_be_in_viewport(ratio=1)
            page.mouse.move(0, 0)
            page.evaluate("document.activeElement.blur()")
            page.evaluate("document.fonts.ready")
            page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            suffix = "-dark" if theme == "dark" else ""
            path = output / f"screenshot-{name}{suffix}.png"
            page.screenshot(path=path, animations="disabled")
            print(path.name, flush=True)


def check_homepage(page: Page, root: str) -> None:
    """Verify that the public homepage loads the screenshot for each selected theme."""
    page.context.clear_cookies()
    page.goto(root)
    images = page.locator("picture img")
    expect(images).to_have_count(len(VIEWS))

    def expect_images(theme: str) -> None:
        """Wait for every screenshot to load at the expected width and in the selected theme."""
        expect(page.locator("html")).to_have_attribute("data-bs-theme", theme)
        images.evaluate_all("imgs => imgs.forEach(img => img.loading = 'eager')")
        page.wait_for_function(
            """dark => [...document.querySelectorAll('picture img')].every(img =>
                img.complete && img.naturalWidth === 1440 &&
                img.naturalHeight === Number(img.getAttribute('height')) &&
                img.currentSrc.endsWith('-dark.png') === dark)""",
            arg=theme == "dark",
        )

    expect_images("dark")
    for theme in ("light", "dark"):
        page.locator(".theme-toggle").click()
        expect_images(theme)
    page.reload()
    expect_images("dark")
    page.evaluate("localStorage.removeItem('pgeye.theme')")
    page.reload()
    expect_images("light")
    page.emulate_media(color_scheme="dark")
    expect_images("dark")


def main() -> None:
    """Capture the demo in a staging directory and publish images after all views render."""
    if sys.argv[1:] == ["--install-browser"]:
        subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
        return
    root = sys.argv[1]
    with sync_playwright() as playwright, TemporaryDirectory(dir=IMAGES) as staging:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": 1440, "height": 900},
            device_scale_factor=1,
            color_scheme="light",
            reduced_motion="reduce",
            locale="en-US",
            timezone_id="UTC",
        )
        page.route(
            "**/*", lambda r: r.continue_() if r.request.url.startswith(root + "/") else r.abort()
        )
        capture(page, root, Path(staging))
        for png in Path(staging).glob("*.png"):
            png.replace(IMAGES / png.name)
        check_homepage(page, root)
        browser.close()


if __name__ == "__main__":
    main()
