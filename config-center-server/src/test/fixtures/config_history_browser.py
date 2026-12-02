"""Verify the history page against a packaged server and an isolated H2 database."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

from jar_process import resolve_java
from standalone_cli import SCOPE, post_scoped, serve_local_h2
from write_outcome import CONFIGS, JAR, ROOT, request


CONFIG_NAME = " Export/限额+% "
HISTORY = CONFIGS + "/history"
SCOPE_URL = urlencode(SCOPE)
KEY_URL = urlencode({**SCOPE, "key": CONFIG_NAME})


def seed_history(port):
    post_scoped(port, CONFIGS, key=CONFIG_NAME.strip(), value="other key").expect()
    first = post_scoped(port, CONFIGS, key=CONFIG_NAME, value="10",
                        description="导出上限", operator="demo", reason="建立初始上限").expect()
    updated = post_scoped(port, CONFIGS, key=CONFIG_NAME, value="20", expectedVersion=1,
                          description="导出上限 <preview>", operator="demo", reason="扩大试用批次").expect()
    restored = post_scoped(port, CONFIGS + "/rollback", key=CONFIG_NAME, targetVersion=1,
                           operator="demo", reason="恢复初始上限").expect()
    assert [(row["version"], row["value"]) for row in (first, updated, restored)] == [(1, "10"), (2, "20"), (3, "10")]

    rows = request(port, "GET", f"{CONFIGS}?{SCOPE_URL}").expect()
    current = next(row for row in rows if row["key"] == CONFIG_NAME)
    history = request(port, "GET", f"{HISTORY}?{KEY_URL}").expect()
    assert current["version"] == 3 and current["value"] == "10", current
    assert [(row["version"], row["value"]) for row in history] == [(3, "10"), (2, "20"), (1, "10")], history
    assert history[0]["action"] == "ROLLBACK" and "恢复初始上限" in history[0]["reason"], history
    print("Independent HTTP readback: v3/10, history [v3/10, v2/20, v1/10].", flush=True)
    return rows, history


def search(page, key, *, from_keyboard=False):
    field = page.locator('[name="key"]')
    field.fill(key)
    submit = page.get_by_role("button", name="查询")
    if from_keyboard:
        field.press("Tab")
        expect(submit).to_be_focused()
        submit.press("Enter")
    else:
        submit.click()


def version_comparison(page, version, value, message):
    expect(page.locator("#results")).to_be_visible()
    expect(page.locator("#current [data-value]")).to_have_text("10")
    expect(page.locator("#selected [data-version]")).to_have_text(f"v{version}")
    expect(page.locator("#selected [data-value]")).to_have_text(value)
    expect(page.locator("#comparison-status")).to_contain_text(message)


def fulfill_rows(route, rows):
    route.fulfill(content_type="application/json", body=json.dumps({"code": 0, "data": rows}))


def check_overlapping_searches(page):
    def pending_history(http_request):
        url = urlsplit(http_request.url)
        return url.path == HISTORY and parse_qs(url.query).get("key") == [CONFIG_NAME]

    blocked = []

    def hold_first_history(route):
        if pending_history(route.request):
            blocked.append(route)
        else:
            route.continue_()

    page.route("**/api/configs/history?*", hold_first_history)
    with page.expect_request(pending_history):
        search(page, CONFIG_NAME)
    expect(page.locator("#lookup-status")).to_contain_text("正在查询")
    with page.expect_event("requestfailed", predicate=pending_history):
        search(page, "missing-next-key")
    expect(page.locator("#lookup-status")).to_contain_text("未找到")
    expect(page.locator("#results")).to_be_hidden()
    assert len(blocked) == 1
    blocked[0].abort()
    page.unroute_all()
    print("The next lookup cancelled the earlier history request and kept its own result.", flush=True)


def compare_long_versions(page, rows, history):
    maximum = (1 << 63) - 1
    current = next(row for row in rows if row["key"] == CONFIG_NAME)
    page.route("**/api/configs?*", lambda route: fulfill_rows(route, [{**current, "version": maximum}]))
    page.route("**/api/configs/history?*", lambda route: fulfill_rows(
        route, [{**history[0], "version": maximum}, {**history[2], "version": maximum - 1}]))
    search(page, CONFIG_NAME)
    expect(page.locator("#current [data-version]")).to_have_text(f"v{maximum}")
    expect(page.locator("#selected [data-version]")).to_have_text(f"v{maximum - 1}")
    expect(page.locator("#comparison-status")).to_contain_text("值相同，版本不同")
    page.unroute_all()
    print("Browser rendered adjacent 19-digit version numbers exactly (controlled responses).", flush=True)


def run_browser(browser, port, run, rows, history):
    origin = f"http://127.0.0.1:{port}"
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    requests, page_errors = [], []
    page.on("request", lambda req: requests.append((req.method, req.url, req.headers)))
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    response = page.goto(origin + "/config-history/index.html")
    assert response.ok, response.status
    page.locator('[name="app"]').fill(SCOPE["app"])
    page.locator('[name="env"]').fill(SCOPE["env"])
    search(page, CONFIG_NAME, from_keyboard=True)
    version_comparison(page, 2, "20", "值不同，版本不同")
    expect(page.locator("#current [data-version]")).to_have_text("v3")
    expect(page.locator("#history strong[data-version]")).to_have_text(["v3", "v2", "v1"])
    expect(page.locator("#history .history-row").first).to_contain_text("回滚")
    expect(page.locator("#history [data-reason]").first).to_contain_text("恢复初始上限")
    expect(page.locator("#selected [data-description]")).to_have_text("导出上限 <preview>")
    expect(page.locator("#selected preview")).to_have_count(0)
    page.screenshot(path=run / "history-desktop.png")
    page.locator("#version").select_option("1")
    version_comparison(page, 1, "10", "值相同，版本不同")
    print("Desktop 1440x900, keyboard submit: v2 differs from v3, v1 and v3 have equal values.", flush=True)

    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    current_box = page.locator("#current").bounding_box()
    selected_box = page.locator("#selected").bounding_box()
    assert current_box["y"] + current_box["height"] <= selected_box["y"], (current_box, selected_box)
    page.screenshot(path=run / "history-narrow.png", full_page=True)
    print("Narrow 390x844: stacked comparisons and no page-level horizontal overflow.", flush=True)

    search(page, " export/限额+% ")
    expect(page.locator("#lookup-status")).to_contain_text("未找到该应用、环境和键名对应的配置")
    expect(page.locator("#results")).to_be_hidden()

    page.route("**/api/configs/history?*", lambda route: route.fulfill(
        status=503, headers={"X-Trace-Id": "plan30-read"}, content_type="application/json",
        body=json.dumps({"code": 5000, "message": "暂时无法读取历史"})))
    search(page, CONFIG_NAME)
    expect(page.locator("#lookup-status")).to_contain_text("HTTP 503，追踪号 plan30-read")
    expect(page.locator("#results")).to_be_hidden()
    page.unroute_all()

    mismatched = [{**row, "version": 2} for row in rows]
    page.route("**/api/configs?*", lambda route: fulfill_rows(route, mismatched))
    search(page, CONFIG_NAME)
    expect(page.locator("#lookup-status")).to_contain_text("当前配置与最新历史未对齐")
    expect(page.locator("#results")).to_be_hidden()
    page.unroute_all()
    print("Empty exact-name lookup, HTTP 503 with trace and mismatched snapshots all reported in the page.", flush=True)

    check_overlapping_searches(page)
    compare_long_versions(page, rows, history)
    search(page, CONFIG_NAME)
    version_comparison(page, 2, "20", "值不同，版本不同")
    assert not page_errors, page_errors
    assert requests and all(method == "GET" and url.startswith(origin + "/") and "x-api-key" not in headers
                            for method, url, headers in requests), requests
    history_queries = [parse_qs(urlsplit(url).query) for _, url, _ in requests if urlsplit(url).path == HISTORY]
    assert {**{name: [value] for name, value in SCOPE.items()}, "key": [CONFIG_NAME], "limit": ["50"]} in history_queries
    print("PASS: page requests used loopback GET and preserved the exact query name.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("chromium", "msedge", "webkit"), default="chromium")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    assert JAR.is_file(), "Build the server JAR with the Maven Wrapper first."
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="config-history-", dir=target))
    print(f"Logs and screenshots: {run}", flush=True)
    with JAR.open("rb") as artifact:
        print(f"Server JAR SHA-256: {hashlib.file_digest(artifact, 'sha256').hexdigest()}", flush=True)
    with sync_playwright() as playwright, serve_local_h2(resolve_java(), run) as (port, _):
        rows, history = seed_history(port)
        engine = playwright.webkit if args.browser == "webkit" else playwright.chromium
        options = {"channel": "msedge"} if args.browser == "msedge" else {}
        with engine.launch(**options) as browser:
            print(f"Browser: {args.browser} {browser.version}", flush=True)
            run_browser(browser, port, run, rows, history)


if __name__ == "__main__":
    main()
