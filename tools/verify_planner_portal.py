"""Exercise the planner, SQL editor, and both visualizations against make demo."""

from __future__ import annotations

import json
import os
from pathlib import Path

from playwright.sync_api import Locator, Page, expect, sync_playwright

QUERY = """SELECT o.customer_id, count(*)
FROM public.orders AS o
JOIN public.orders AS earlier ON earlier.id = o.customer_id
WHERE o.customer_id > $1
GROUP BY o.customer_id
ORDER BY count(*) DESC
LIMIT 25"""
QUERY_BOX = """el => {
    const rect = el.getBoundingClientRect();
    const panel = el.closest("aside").getBoundingClientRect();
    return [rect.x - panel.x, rect.y - panel.y, el.clientWidth, el.clientHeight, el.scrollTop];
}"""


def camera(graph: Locator) -> list[float]:
    return graph.locator(".pg-plan-stage").evaluate("""el => {
        const m = new DOMMatrix(getComputedStyle(el).transform);
        return [m.a, m.e, m.f];
    }""")


def check_camera(page: Page, graph: Locator) -> None:
    viewport = graph.locator(".pg-plan-viewport")
    viewport.evaluate("el => el.scrollIntoView({block:'start',behavior:'instant'})")
    bounds = viewport.bounding_box()
    assert bounds and bounds["height"] >= 800
    px, py = 42, 165
    x, y = bounds["x"] + px, bounds["y"] + py
    scale, tx, ty = camera(graph)
    page.mouse.move(x, y)
    page.mouse.wheel(0, -190)
    page.wait_for_function(
        """old => {
            const stage = document.querySelector('.pg-plan-stage');
            return new DOMMatrix(getComputedStyle(stage).transform).a > old;
        }""",
        arg=scale,
    )
    after, ax, ay = camera(graph)
    assert abs((px - tx) * after / scale + ax - px) < 1
    assert abs((py - ty) * after / scale + ay - py) < 1
    page.mouse.down()
    page.mouse.move(x + 65, y + 37, steps=4)
    page.mouse.up()
    _, bx, by = camera(graph)
    assert abs(bx - ax - 65) < 1 and abs(by - ay - 37) < 1
    page.get_by_role("button", name="Fit graph").click()


def check(page: Page, root: str, password: str) -> None:
    page.goto(f"{root}/app/login")
    page.get_by_label("Email", exact=True).fill("operator@storefront.example")
    page.get_by_role("button", name="Continue", exact=True).click()
    page.get_by_label("Password", exact=True).fill(password)
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.wait_for_url("**/overview")
    page.goto(page.url.rsplit("/", 1)[0] + "/queries")
    lab = page.locator("#pg-navigation").get_by_role("link", name="Query Lab Beta", exact=True)
    lab.click()
    expect(lab).to_have_attribute("aria-current", "page")
    expect(page.get_by_role("heading", name="Query Lab Beta", exact=True)).to_be_visible()
    page.get_by_label("Database", exact=True).select_option("storefront")
    editor = page.get_by_role("textbox", name="SQL query")
    editor.click()
    for prefix, name in [
        ("SEL", "SELECT"),
        ("SELECT * FROM public.ord", "orders"),
        ("SELECT public.orders.cust", "customer_id"),
        ("SELECT * FROM public.orders AS o WHERE o.cust", "customer_id"),
    ]:
        editor.fill(prefix)
        editor.press("End")
        editor.press("Control+Space")
        page.get_by_role("option", name=name, exact=True).click()
        expect(editor).to_contain_text(name)
        editor.press("Escape")
    editor.fill("/*\n" + " Catalog fixture\n" * 12 + "*/\n" + QUERY)
    mode = page.get_by_label("Parameter mode")
    mode.select_option("custom")
    values = page.get_by_label("Parameter values (JSON array)")
    expect(values).to_have_value("")
    build = page.get_by_role("button", name="Build baseline")
    build.click()
    expect(values).to_be_focused()
    expect(values).to_have_accessible_description(
        "This query needs one value for $1. Enter it in a JSON array."
    )
    values.fill("[42]")
    build.click()
    expect(page.locator(".pg-plan-workspace")).to_be_visible(timeout=60_000)
    mode.select_option("generic")
    build.click()
    graph = page.locator(".pg-plan-workspace")
    expect(graph).to_be_visible(timeout=60_000)
    graph.evaluate("el => el.scrollIntoView({block:'center', behavior:'instant'})")
    check_camera(page, graph)
    source = graph.locator(".pg-plan-source")
    source.evaluate("el => {el.scrollTop = 40}")
    previous = source.evaluate(QUERY_BOX)
    assert previous[-1] == 40
    for node in graph.locator(".pg-plan-operation").all():
        node.hover()
        assert source.evaluate(QUERY_BOX) == previous
    graph.locator(".pg-plan-operation").filter(has_text="Limit").first.click()
    expect(source.locator("[data-matched=true]").first).to_have_text("LIMIT 25")
    picked = graph.locator(".pg-plan-operation[aria-pressed=true]").get_attribute("aria-label")
    position = camera(graph)
    details_tab = graph.get_by_role("tab", name="SQL & details")
    decisions_tab = graph.get_by_role("tab", name="Decision tree")
    decisions_tab.click()
    decisions = graph.get_by_role("tabpanel", name="Decision tree")
    expect(decisions).to_be_visible()
    expect(source).to_be_hidden()
    groups = decisions.locator(".pg-plan-decision-group")
    expect(groups.first).to_be_visible()
    for group in groups.all():
        group.locator("summary").click()
        expect(group.locator(".pg-plan-comparison, .pg-plan-events").first).to_be_visible()
        if group.get_by_role("columnheader", name="Retained").count():
            expect(group.get_by_role("columnheader", name="Discarded").first).to_be_visible()
            break
    else:
        raise AssertionError("The join trace did not include competing paths")
    decisions.get_by_text("Chronological trace", exact=False).first.click()
    expect(decisions.locator(".pg-plan-events").last).to_be_visible()
    decisions_tab.focus()
    decisions_tab.press("ArrowLeft")
    expect(details_tab).to_have_attribute("aria-selected", "true")
    assert source.evaluate(QUERY_BOX) == previous
    assert camera(graph) == position
    assert (
        graph.locator(".pg-plan-operation[aria-pressed=true]").get_attribute("aria-label") == picked
    )
    page.get_by_role("button", name="Flame", exact=True).click()
    graph.locator(".pg-plan-bar").filter(has_text="Sort").first.hover()
    expect(source.locator("[data-matched=true]").first).to_contain_text("ORDER BY")
    expect(page.get_by_label("Table rows public.orders", exact=True)).to_have_count(0)
    page.get_by_text("public.orders", exact=True).first.click()
    page.get_by_label("Table rows public.orders", exact=True).fill("1000")
    # With the catalog loaded, index validation and replanning run entirely in the worker.
    page.context.set_offline(True)
    page.get_by_role("button", name="Add hypothetical index").click()
    ddl = page.get_by_role("textbox", name="CREATE INDEX SQL")
    expect(ddl).to_contain_text('ON "public"."orders"')
    ddl.fill(
        "CREATE INDEX orders_whatif_compound ON public.orders "
        "(customer_id DESC NULLS LAST, placed_at) "
        'INCLUDE ("id") WHERE customer_id IS NOT NULL'
    )
    page.get_by_role("button", name="Apply index").click()
    edit = page.get_by_role("button", name="Edit orders_whatif_compound")
    expect(edit).to_be_visible()
    edit.click()
    ddl = page.get_by_role("textbox", name="CREATE INDEX SQL")
    expect(ddl).to_contain_text("DESC NULLS LAST")
    expect(ddl).to_contain_text('INCLUDE ("id")')
    ddl.fill("CREATE INDEX test_bad ON public.orders (unknown_column)")
    page.get_by_role("button", name="Apply index").click()
    expect(page.get_by_role("alert").filter(has_text="unknown_column")).to_be_visible()
    ddl.fill(
        "CREATE INDEX scenario_brin ON public.orders USING brin (placed_at) "
        "WITH (pages_per_range=16)"
    )
    page.get_by_role("button", name="Apply index").click()
    expect(page.get_by_role("button", name="Edit scenario_brin")).to_be_visible()
    page.get_by_role("button", name="Run scenario").click()
    expect(page.get_by_text("What-if scenario", exact=True)).to_be_visible(timeout=15_000)
    copy = graph.locator("aside").get_by_role("button", name="Copy plan JSON")
    copy.click()
    scenario = json.loads(page.evaluate("navigator.clipboard.readText()"))
    page.get_by_role("button", name="Simulated baseline").click()
    graph.get_by_role("tab", name="Decision tree").click()
    copy.click()
    baseline = json.loads(page.evaluate("navigator.clipboard.readText()"))
    assert baseline[0]["Plan"]["Total Cost"] != scenario[0]["Plan"]["Total Cost"]
    page.context.set_offline(False)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    page.get_by_role("button", name="EXPLAIN output", exact=True).click()
    page.get_by_role("textbox", name="SQL query").fill("")
    long_name = "LongOperation" * 12
    page.get_by_label("Observed plan", exact=True).fill(
        json.dumps(
            {
                "Plan": {
                    "Node Type": long_name,
                    "Relation Name": "long_table_" * 9,
                    "Plan Rows": 2,
                    "Total Cost": 5,
                }
            }
        )
    )
    page.get_by_role("button", name="Inspect plan", exact=True).click()
    label = graph.locator(".pg-plan-opname > span")
    expect(label).to_have_text(long_name)
    assert label.evaluate(
        "el => el.scrollWidth > el.clientWidth && getComputedStyle(el).textOverflow === 'ellipsis'"
    )
    graph.get_by_role("tab", name="Decision tree").click()
    expect(graph.get_by_role("tabpanel", name="Decision tree")).to_contain_text("Replay the SQL")
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    observed = {
        "Plan": {"Node Type": "Result", "Total Cost": 47},
        "Query Text": "SELECT 1 WHERE $1::bigint = 9007199254740993",
    }
    page.get_by_label("Observed plan", exact=True).fill(json.dumps(observed))
    expect(editor).to_have_text(observed["Query Text"])
    mode.select_option("custom")
    values.fill("[9007199254740993]")
    with page.expect_request(lambda req: "/planner/catalog" in req.url) as catalog:
        build.click()
    request = catalog.value.post_data_json
    assert isinstance(request, dict) and request["references"] == []
    simulated = page.get_by_role("button", name="Simulated baseline")
    expect(simulated).to_have_attribute("aria-pressed", "true")
    copy.click()
    assert (
        "One-Time Filter"
        not in json.loads(page.evaluate("navigator.clipboard.readText()"))[0]["Plan"]
    )
    page.get_by_role("button", name="Observed plan").click()
    copy.click()
    assert json.loads(page.evaluate("navigator.clipboard.readText()")) == [observed]


def check_partition_sizes(page: Page) -> None:
    """Exercise real partition planning with a catalog the Storefront fixture lacks."""
    table: dict[str, object] = {
        "schema_name": "public",
        "name": "events",
        "columns": [{"name": "id", "type": "integer", "nullable": False}],
        "indexes": [],
        "foreign_keys": [],
        "rows": 0,
        "pages": 0,
        "partition_by": {"strategy": "range", "columns": ["id"]},
    }
    leaf = {
        **table,
        "name": "events_1",
        "catalog_tuples": 1000,
        "catalog_pages": 10,
        "rows": 1000,
        "pages": 10,
        "partition_by": None,
        "partition_parent": {
            "schema_name": "public",
            "name": "events",
            "bounds": "FOR VALUES FROM (0) TO (10000)",
        },
    }
    page.route(
        "**/planner/catalog",
        lambda route: route.fulfill(
            json={"relations": [table, leaf], "warnings": [], "settings": {}}
        ),
    )
    page.get_by_role("button", name="SQL query", exact=True).click()
    page.get_by_role("textbox", name="SQL query").fill("SELECT * FROM events")
    page.get_by_label("Parameter mode").select_option("generic")
    page.get_by_role("button", name="Build baseline").click()
    tables = page.locator(".pg-plan-relation summary")
    tables.filter(has=page.get_by_text("public.events", exact=True)).click()
    expect(page.get_by_text("Open a leaf partition", exact=False)).to_be_visible()
    expect(page.get_by_label("Table rows public.events", exact=True)).to_have_count(0)
    tables.filter(has=page.get_by_text("public.events_1", exact=True)).click()
    page.get_by_label("Heap pages public.events_1", exact=True).fill("30")
    page.get_by_role("button", name="Run scenario").click()
    expect(page.get_by_role("button", name="What-if scenario")).to_contain_text("1,000")
    rows = page.get_by_label("Table rows public.events_1", exact=True)
    rows.fill("123456789")
    expect(rows).to_have_value("123456789")
    rows.fill("2000")
    page.get_by_role("button", name="Run scenario").click()
    expect(page.get_by_role("button", name="What-if scenario")).to_contain_text("2,000")


def check_primary_key_edit(page: Page) -> None:
    index_sql = "CREATE UNIQUE INDEX invoices_pkey ON public.invoices (id)"
    table: dict[str, object] = {
        "schema_name": "public",
        "name": "invoices",
        "columns": [
            {"name": "id", "type": "integer", "nullable": False},
            {"name": "amount", "type": "integer", "nullable": True},
        ],
        "indexes": [
            {"name": "invoices_pkey", "columns": ["id"], "definition": index_sql, "primary": True}
        ],
        "foreign_keys": [],
    }
    page.route(
        "**/planner/catalog",
        lambda route: route.fulfill(json={"relations": [table], "settings": {}, "warnings": []}),
    )
    # The CTE reads the table of the same name. Selecting amount requires its primary key.
    page.get_by_role("textbox", name="SQL query").fill(
        "WITH invoices AS (SELECT id, amount FROM invoices GROUP BY id) SELECT * FROM invoices"
    )
    with page.expect_request(lambda req: "/planner/catalog" in req.url) as request:
        page.get_by_role("button", name="Build baseline").click()
    payload = request.value.post_data_json
    assert isinstance(payload, dict)
    assert payload["references"] == [{"name": "invoices", "schema_name": None}]
    page.get_by_text("public.invoices", exact=True).first.click()
    page.get_by_role("button", name="Edit invoices_pkey").click()
    page.get_by_role("textbox", name="CREATE INDEX SQL").fill(index_sql + " INCLUDE (amount)")
    page.get_by_role("button", name="Apply index").click()
    page.get_by_role("button", name="Run scenario").click()
    expect(page.get_by_role("button", name="What-if scenario")).to_have_attribute(
        "aria-pressed", "true"
    )


def check_recommendations(page: Page, target_url: str) -> None:
    page.goto(target_url + "/indexes")
    card = page.locator("#index-recommendations")
    table = card.get_by_role("table", name="Index Recommendations")
    table.get_by_role("link", name="tracking_number").click()
    impact = page.get_by_role("table", name="Query impact")
    lookup = impact.get_by_role("row").filter(has_text="tracking_number")
    costs = lookup.get_by_role("cell")
    current_cost, proposed_cost = costs.nth(3).inner_text(), costs.nth(4).inner_text()
    lookup.get_by_role("link", name="Inspect plan").click()
    scenario = page.get_by_role("button", name="What-if scenario")
    expect(scenario).to_have_attribute("aria-pressed", "true", timeout=60_000)
    expect(page.get_by_role("button", name="Simulated baseline")).to_contain_text(current_cost)
    expect(scenario).to_contain_text(proposed_cost)
    stale = page.evaluate("""() => {
        const url = new URL(location.href);
        url.searchParams.set('evidence', '2000-01-01T00:00:00Z');
        return url.href;
    }""")
    page.goto(stale)
    page.get_by_role("link", name="View recommendation").click()
    expect(impact).to_be_visible()


def main() -> None:
    password = os.environ.get("PGEYE_DEMO_PASSWORD") or Path(".pgeye-demo/password").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        try:
            page = browser.new_page(
                permissions=["clipboard-read", "clipboard-write"],
                viewport={"width": 1440, "height": 1000},
            )
            check(
                page, os.environ.get("PGEYE_PORTAL_URL", "http://127.0.0.1:5173"), password.strip()
            )
            check_partition_sizes(page)
            check_primary_key_edit(page)
            page.unroute_all()
            check_recommendations(page, page.url.split("/planner", 1)[0])
        finally:
            browser.close()
    print("Planner portal checks passed.")


if __name__ == "__main__":
    main()
