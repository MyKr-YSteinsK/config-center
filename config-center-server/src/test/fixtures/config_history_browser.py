"""Verify the history page against a packaged server and an isolated H2 database."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from threading import Barrier
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

from jar_process import LoggedProcess, resolve_java
from standalone_cli import (CACHE_FILE, CLIENT_JAR, EXPORT_IDS, FEATURES, KEY, SCOPE, USER, check_export_batch,
                            client_command, config_value, export_session, pending_waiters, post_scoped, serve_local_h2,
                            wait_for_confirmed_round, wait_for_watch_progress)
from write_outcome import CONFIGS, JAR, ROOT, TRACE, drop, request


CONFIG_NAME = " Export/限额+% "
PAGED_NAME = " Export/档案+% "
DIFF_NAME = " Draft/对照+% "
RACE_NAME = " Export/同步+% "
WRITE_STORY_NAME = "write-safety.demo"
MULTI_SCOPE = {**SCOPE, "env": "multi-key"}
MULTI_SCOPE_API_KEY = "history-multi-key-fixture-only"
BATCH_LIMIT = "batch.limit"
NOTICE_MODE = "notice.mode"
WALKTHROUGH_SCOPE = {"app": "demo-app", "env": "dev"}
WALKTHROUGH_KEY = "export.limit"
WALKTHROUGH_API_KEY = "interview-demo-only"
WALKTHROUGH_REASON = "Restore the original export limit"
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
    expect(page.locator("#target-title")).to_have_text("当前版本")
    expect(page.locator("#target [data-value]")).to_have_text("10")
    expect(page.locator("#selected [data-version]")).to_have_text(f"v{version}")
    expect(page.locator("#selected [data-value]")).to_have_text(value)
    expect(page.locator("#comparison-status")).to_contain_text(message)


def fulfill_rows(route, rows):
    route.fulfill(content_type="application/json", body=json.dumps({"code": 0, "data": rows}))


def lookup_across_write(page, port):
    first = post_scoped(port, CONFIGS, key=RACE_NAME, value="10").expect()
    assert (first["version"], first["value"]) == (1, "10"), first
    waiting_history = []
    written = False

    def hold_history_until_write(route):
        if written:
            route.continue_()
        else:
            waiting_history.append(route)

    def read_current_then_write(route):
        nonlocal written
        response = route.fetch()
        current = next(row for row in response.json()["data"] if row["key"] == RACE_NAME)
        assert (current["version"], current["value"]) == (1, "10"), current
        updated = post_scoped(port, CONFIGS, key=RACE_NAME, value="20", expectedVersion=1).expect()
        assert (updated["version"], updated["value"]) == (2, "20"), updated
        written = True
        route.fulfill(response=response)
        for pending in waiting_history:
            pending.continue_()

    page.route("**/api/configs/history?*", hold_history_until_write, times=1)
    page.route("**/api/configs?*", read_current_then_write, times=1)
    with page.expect_response(lambda response: urlsplit(response.url).path == HISTORY) as first_history:
        search(page, RACE_NAME)
    rows = first_history.value.json()["data"]
    assert [(row["version"], row["value"]) for row in rows] == [(2, "20"), (1, "10")], rows
    print("Committed v2 between the real current list read (v1) and the first history read (v2).", flush=True)


def check_value_diff(page, port, run):
    before = 'head=相同\r\nlimit=10\r\nrepeat=value\r\nlegacy=on\r\nleave=<preview>\r\nrepeat=value\r\nfooter=ok\n'
    after = 'head=相同\r\nlimit=20\r\nrepeat=value\r\nleave=<preview>\r\nadded=<preview>\r\nrepeat=value\r\nfooter=ok'
    for version, value in ((1, before), (2, after)):
        reply = post_scoped(port, CONFIGS, key=DIFF_NAME, value=value, reason=f"文本版本 {version}").expect()
        assert (reply["version"], reply["value"]) == (version, value), reply
    query = urlencode({**SCOPE, "key": DIFF_NAME})
    history = request(port, "GET", f"{HISTORY}?{query}").expect()
    assert [(row["version"], row["value"]) for row in history] == [(2, after), (1, before)], history

    page.set_viewport_size({"width": 1440, "height": 900})
    search(page, DIFF_NAME)
    expect(page.locator("#target [data-version]")).to_have_text("v2")
    assert page.locator("#target [data-value]").text_content() == after
    assert page.locator("#selected [data-value]").text_content() == before
    summary = page.locator("#value-diff summary")
    changes = page.locator("#diff-lines .diff-line")
    expect(changes).to_have_count(0)
    summary.focus()
    summary.press("Enter")
    expect(summary).to_be_focused()
    expect(page.locator("#diff-summary")).to_have_text("v1 → v2 · 删除 3 行 · 新增 3 行")
    rendered = changes.evaluate_all("""
        rows => rows.map(row => [
            row.dataset.change,
            row.querySelector("[data-line-position]").textContent,
            row.querySelector("[data-line-text]").textContent,
            row.querySelector("[data-line-ending]").textContent
        ])
    """)
    assert rendered == [
        ["removed", "删除 2", "limit=10", "CRLF"],
        ["added", "新增 2", "limit=20", "CRLF"],
        ["removed", "删除 4", "legacy=on", "CRLF"],
        ["added", "新增 5", "added=<preview>", "CRLF"],
        ["removed", "删除 7", "footer=ok", "LF"],
        ["added", "新增 7", "footer=ok", "无换行"],
    ], rendered
    expect(page.locator("#diff-lines preview")).to_have_count(0)
    page.screenshot(path=run / "value-diff-desktop.png", full_page=True)
    print("The packaged page marked six exact line edits, including the removed final LF.", flush=True)

    rolled_back = post_scoped(port, CONFIGS + "/rollback", key=DIFF_NAME, targetVersion=1,
                              reason="恢复原始文本").expect()
    assert (rolled_back["version"], rolled_back["value"]) == (3, before), rolled_back
    search(page, DIFF_NAME)
    expect(page.locator("#target [data-version]")).to_have_text("v3")
    summary.click()
    expect(page.locator("#diff-summary")).to_have_text("v2 → v3 · 删除 3 行 · 新增 3 行")
    expect(page.locator("#diff-lines [data-change=added] [data-line-text]").first).to_have_text("limit=10")
    page.locator("#version").select_option("1")
    expect(page.locator("#comparison-status")).to_contain_text("值相同，版本不同")
    expect(page.locator("#value-diff")).to_be_hidden()
    expect(changes).to_have_count(0)
    print("Rollback reversed the marked edits. Comparing two equal values hid and cleared the diff.", flush=True)

    target = page.get_by_role("combobox", name="对照版本", exact=True)
    expect(target.locator("option")).to_have_text(["当前 v3", "v2 · 更新", "v1 · 创建"])
    page.locator("#version").press("Tab")
    expect(target).to_be_focused()
    target.select_option("2")
    expect(page.locator("#target-title")).to_have_text("对照历史")
    expect(page.locator("#target [data-version]")).to_have_text("v2")
    assert page.locator("#target [data-value]").text_content() == after
    assert page.locator("#selected [data-value]").text_content() == before
    expect(page.locator("#diff-summary")).to_have_text("v1 → v2 · 删除 3 行 · 新增 3 行")
    expect(page.locator("#diff-lines [data-change=removed] [data-line-text]").first).to_have_text("limit=10")
    expect(page.locator("#diff-lines [data-change=added] [data-line-text]").first).to_have_text("limit=20")
    page.screenshot(path=run / "history-pair-desktop.png", full_page=True)
    target.select_option("1")
    expect(page.locator("#comparison-status")).to_contain_text("值相同，同一版本")
    expect(page.locator("#value-diff")).to_be_hidden()
    expect(changes).to_have_count(0)
    target.select_option("")
    expect(page.locator("#target-title")).to_have_text("当前版本")
    expect(page.locator("#target [data-version]")).to_have_text("v3")
    expect(page.locator("#comparison-status")).to_contain_text("值相同，版本不同")
    live = request(port, "GET", f"{CONFIGS}?{SCOPE_URL}").expect()
    current = next(row for row in live if row["key"] == DIFF_NAME)
    assert (current["version"], current["value"]) == (3, before), current
    target.select_option("2")
    print("Compared historical v1 to v2 with current v3, checked the same-version case, then returned to v3.", flush=True)

    no_final_newline = before.removesuffix("\n")
    updated = post_scoped(port, CONFIGS, key=DIFF_NAME, value=no_final_newline, expectedVersion=3).expect()
    assert (updated["version"], updated["value"]) == (4, no_final_newline), updated
    search(page, DIFF_NAME)
    expect(page.locator("#target [data-version]")).to_have_text("v4")
    expect(target).to_have_value("")
    summary.click()
    expect(page.locator("#diff-summary")).to_have_text("v3 → v4 · 删除 1 行 · 新增 1 行")
    expect(page.locator("#diff-lines [data-line-text]")).to_have_text(["footer=ok", "footer=ok"])
    expect(page.locator("#diff-lines [data-line-ending]")).to_have_text(["LF", "无换行"])
    print("When only the final newline changed, it was the only pair of marked rows.", flush=True)

    long_value = "限" * 2000
    for version, value in ((1, "original"), (2, long_value)):
        reply = post_scoped(port, CONFIGS, key=DIFF_NAME + "wrap", value=value).expect()
        assert (reply["version"], reply["value"]) == (version, value), reply
    page.set_viewport_size({"width": 390, "height": 844})
    search(page, DIFF_NAME + "wrap")
    expect(page.locator("#target [data-version]")).to_have_text("v2")
    summary.click()
    expect(page.locator("#diff-summary")).to_have_text("v1 → v2 · 删除 1 行 · 新增 1 行")
    assert page.locator("#diff-lines [data-change=added] [data-line-text]").text_content() == long_value
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert page.locator("#diff-lines").evaluate("list => list.scrollHeight > list.clientHeight")
    page.screenshot(path=run / "value-diff-narrow.png", full_page=True)
    print("A 2000-character line remained available in the scrollable narrow diff without horizontal page overflow.", flush=True)


def check_overlapping_searches(page, mismatched=None):
    def pending_history(http_request):
        url = urlsplit(http_request.url)
        return url.path == HISTORY and parse_qs(url.query).get("key") == [CONFIG_NAME]

    hold_attempt = 1 if mismatched is None else 2
    routed = []
    attempts = 0

    def hold_history(route):
        if pending_history(route.request):
            routed.append(route)
            if len(routed) == hold_attempt:
                return
        route.continue_()

    def held_attempt(http_request):
        nonlocal attempts
        if not pending_history(http_request):
            return False
        attempts += 1
        return attempts == hold_attempt

    if mismatched is not None:
        page.route("**/api/configs?*", lambda route: fulfill_rows(route, mismatched))
    page.route("**/api/configs/history?*", hold_history)
    with page.expect_request(held_attempt):
        search(page, CONFIG_NAME)
    status = "正在查询" if mismatched is None else "正在重新读取"
    expect(page.locator("#lookup-status")).to_contain_text(status)
    expect(page.locator("#results")).to_be_hidden()
    with page.expect_event("requestfailed", predicate=pending_history):
        search(page, "missing-next-key")
    expect(page.locator("#lookup-status")).to_contain_text("未找到")
    expect(page.locator("#results")).to_be_hidden()
    assert len(routed) == hold_attempt
    routed[-1].abort()
    page.unroute_all()
    print(f"The next lookup cancelled history request {hold_attempt} and kept its own result.", flush=True)


def compare_long_versions(page, rows, history):
    maximum = (1 << 63) - 1
    current = next(row for row in rows if row["key"] == CONFIG_NAME)
    page.route("**/api/configs?*", lambda route: fulfill_rows(route, [{**current, "version": maximum}]))
    cursor = str(maximum - 49)
    page_requests = []

    def version_page(route):
        query = parse_qs(urlsplit(route.request.url).query)
        if "beforeVersion" in query:
            assert query["beforeVersion"] == [cursor], query
            page_requests.append(query["beforeVersion"][0])
            if len(page_requests) == 1:
                fulfill_rows(route, [{**history[2], "version": int(cursor)}])
            else:
                fulfill_rows(route, [
                    *({**history[2], "key": CONFIG_NAME.strip(), "version": maximum - offset} for offset in range(50, 99)),
                    {**history[2], "version": 1},
                ])
        else:
            fulfill_rows(route, [
                {**history[0], "version": maximum},
                *({**history[2], "version": maximum - offset} for offset in range(1, 50)),
            ])

    page.route("**/api/configs/history?*", version_page)
    search(page, CONFIG_NAME)
    expect(page.locator("#target [data-version]")).to_have_text(f"v{maximum}")
    expect(page.locator("#selected [data-version]")).to_have_text(f"v{maximum - 1}")
    expect(page.locator("#comparison-status")).to_contain_text("值相同，版本不同")
    button = page.get_by_role("button", name="加载更早版本")
    button.click()
    expect(page.locator("#history-status")).to_contain_text("历史版本顺序异常")
    expect(page.locator("#history-count")).to_have_text("50 个版本")
    button.click()
    expect(page.locator("#history-count")).to_have_text("100 个版本")
    expect(button).to_be_disabled()
    page.get_by_role("button", name=f"将 v{maximum - 50} 设为起始版本").click()
    expect(page.locator("#selected [data-version]")).to_have_text(f"v{maximum - 50}")
    page.locator("#target-version").select_option(str(maximum - 51))
    expect(page.locator("#target [data-version]")).to_have_text(f"v{maximum - 51}")
    expect(page.locator("#target [data-original-name]")).to_contain_text(f'键 "{CONFIG_NAME.strip()}"')
    assert page_requests == [cursor, cursor], page_requests
    page.unroute_all()
    print(f"Exact 19-digit beforeVersion={cursor}. Duplicate boundary rejected, full page ending at v1 stopped.", flush=True)


def paging_cursor(http_request, key, cursor):
    url = urlsplit(http_request.url)
    query = parse_qs(url.query)
    return url.path == HISTORY and query == {
        **{name: [value] for name, value in SCOPE.items()},
        "key": [key], "limit": ["50"], "beforeVersion": [cursor],
    }


def check_paginated_history(page, port, run, requests):
    for version in range(1, 106):
        row = post_scoped(port, CONFIGS, key=PAGED_NAME, value=str(version), reason=f"版本 {version}").expect()
        assert (row["version"], row["value"]) == (version, str(version)), row
    for before, expected in ((56, range(55, 5, -1)), (6, range(5, 0, -1))):
        query = urlencode({**SCOPE, "key": PAGED_NAME, "limit": 50, "beforeVersion": before})
        history = request(port, "GET", f"{HISTORY}?{query}").expect()
        assert [row["version"] for row in history] == list(expected), before

    search(page, PAGED_NAME)
    expect(page.locator("#target [data-version]")).to_have_text("v105")
    expect(page.locator("#history-count")).to_have_text("50 个版本")
    titles = page.locator("#history strong[data-version]")
    expect(titles.last).to_have_text("v56")
    page.locator("#version").select_option("80")
    target = page.locator("#target-version")
    target.select_option("79")
    button = page.get_by_role("button", name="加载更早版本")
    expect(button).to_be_visible()

    # Editing the input alone does not change the scope of the loaded comparison.
    page.locator('[name="key"]').fill(CONFIG_NAME)
    page.route("**/api/configs/history?*", lambda route: route.fulfill(
        status=503, headers={"X-Trace-Id": "plan31-page"}, content_type="application/json",
        body=json.dumps({"code": 5000, "message": "暂时无法读取更早版本"})))
    with page.expect_request(lambda outgoing: paging_cursor(outgoing, PAGED_NAME, "56")):
        button.press("Enter")
    expect(page.locator("#history-status")).to_contain_text("HTTP 503，追踪号 plan31-page")
    expect(button).to_be_enabled()
    expect(page.locator("#selected [data-version]")).to_have_text("v80")
    expect(page.locator("#target [data-version]")).to_have_text("v79")
    expect(titles).to_have_count(50)
    page.unroute_all()
    print("A failed page kept all 50 versions and the selected v80 to v79 comparison.", flush=True)

    written = post_scoped(port, CONFIGS, key=PAGED_NAME, value="106", expectedVersion=105).expect()
    assert written["version"] == 106
    current = request(port, "GET", f"{CONFIGS}?{SCOPE_URL}").expect()
    assert next(row for row in current if row["key"] == PAGED_NAME)["version"] == 106
    with page.expect_request(lambda outgoing: paging_cursor(outgoing, PAGED_NAME, "56")):
        button.press("Enter")
    expect(page.locator("#history-count")).to_have_text("100 个版本")
    expect(titles.last).to_have_text("v6")
    expect(button).to_be_focused()

    with page.expect_request(lambda outgoing: paging_cursor(outgoing, PAGED_NAME, "6")):
        button.press("Enter")
    expect(titles).to_have_text([f"v{version}" for version in range(105, 0, -1)])
    expect(page.locator("#history-count")).to_have_text("105 个版本")
    expect(button).to_be_disabled()
    expect(page.locator("#history-status")).to_have_text("已到最早版本。")
    expect(page.locator("#target [data-version]")).to_have_text("v79")
    expect(page.locator("#selected [data-version]")).to_have_text("v80")
    target.select_option("")
    expect(page.locator("#target [data-version]")).to_have_text("v105")
    page.get_by_role("button", name="将 v1 设为起始版本").click()
    target.select_option("6")
    expect(page.locator("#target [data-version]")).to_have_text("v6")
    expect(page.locator("#target [data-value]")).to_have_text("6")
    expect(page.locator("#selected [data-version]")).to_have_text("v1")
    expect(page.locator("#selected [data-value]")).to_have_text("1")
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert page.locator("#history").evaluate("list => list.scrollHeight > list.clientHeight")
    page.screenshot(path=run / "history-pagination.png", full_page=True)
    print("Loaded 50 + 50 + 5 versions. Returned to v105, then compared two newly loaded versions, v1 and v6.", flush=True)

    search(page, PAGED_NAME)
    expect(page.locator("#target [data-version]")).to_have_text("v106")
    expect(target).to_have_value("")
    expect(button).to_be_visible()
    page.context.set_offline(True)
    try:
        check_disconnected_lookup(page, requests, PAGED_NAME)
        expect(page.locator("#target-title")).to_have_text("上次读取的当前版本")
    finally:
        page.context.set_offline(False)
    search(page, PAGED_NAME)
    expect(page.locator("#lookup-status")).to_be_empty()
    expect(button).to_be_visible()
    print("An offline refresh left the last 50 versions available and suspended pagination until a fresh lookup.",
          flush=True)
    blocked = []

    def hold_older_page(route):
        if paging_cursor(route.request, PAGED_NAME, "57"):
            blocked.append(route)
        else:
            route.continue_()

    page.route("**/api/configs/history?*", hold_older_page)
    with page.expect_request(lambda outgoing: paging_cursor(outgoing, PAGED_NAME, "57")):
        button.click()
    expect(page.locator("#history-status")).to_have_text("正在读取更早版本…")
    expect(button).to_be_disabled()
    button.press("Enter")
    with page.expect_event("requestfailed", predicate=lambda outgoing: paging_cursor(outgoing, PAGED_NAME, "57")):
        search(page, CONFIG_NAME)
    expect(page.locator("#target [data-version]")).to_have_text("v3")
    expect(titles).to_have_text(["v3", "v2", "v1"])
    expect(target.locator("option")).to_have_text(["当前 v3", "v2 · 更新", "v1 · 创建"])
    expect(button).to_be_hidden()
    assert len(blocked) == 1
    blocked[0].abort()
    page.unroute_all()
    print("Switched to a different key during pagination. Exactly one older-page request was cancelled.", flush=True)


def assert_lookup_pairs(requests, key, count, *, scope=SCOPE):
    urls = [urlsplit(url) for _, url, _ in requests]
    list_query = {name: [value] for name, value in scope.items()}
    history_query = {**list_query, "key": [key], "limit": ["50"]}
    assert [parse_qs(url.query) for url in urls if url.path == CONFIGS] == [list_query] * count, urls
    assert [parse_qs(url.query) for url in urls if url.path == HISTORY] == [history_query] * count, urls


def check_disconnected_lookup(page, requests, key, *, scope=SCOPE):
    start = len(requests)
    selection = page.locator("#version").input_value()
    target = page.locator("#target-version").input_value()
    versions = page.locator("#history strong[data-version]").all_text_contents()
    search(page, key)
    expect(page.locator("#lookup-status")).to_contain_text("下方是上次成功查询的结果")
    expect(page.locator("#lookup")).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("#results")).to_be_visible()
    expect(page.locator("#version")).to_have_value(selection)
    expect(page.locator("#target-version")).to_have_value(target)
    expect(page.locator("#target-version option").first).to_have_text(f"上次读取 {versions[0]}")
    expect(page.locator("#history strong[data-version]")).to_have_text(versions)
    expect(page.locator("#load-older")).to_be_hidden()
    assert_lookup_pairs(requests[start:], key, 1, scope=scope)


def read_write_story(port):
    current = request(port, "GET", f"{CONFIGS}/{WRITE_STORY_NAME}?{SCOPE_URL}").expect()
    history_query = urlencode({**SCOPE, "key": WRITE_STORY_NAME})
    history = request(port, "GET", f"{HISTORY}?{history_query}").expect()
    revision = request(port, "GET", f"{CONFIGS}/watch?{SCOPE_URL}&sinceVersion=0&timeoutSeconds=1").expect()
    return current, history, revision["latestVersion"]


def check_write_story(page, port):
    created = post_scoped(port, CONFIGS, key=WRITE_STORY_NAME, value="10",
                          operator="seed", reason="Original value").expect()
    assert created["version"] == 1, created
    _, _, initial_revision = read_write_story(port)
    ready = Barrier(2)

    def save(operator, value):
        read = request(port, "GET", f"{CONFIGS}/{WRITE_STORY_NAME}?{SCOPE_URL}").expect()
        assert (read["version"], read["value"]) == (1, "10"), read
        ready.wait(timeout=10)
        return operator, value, post_scoped(port, CONFIGS, key=WRITE_STORY_NAME, value=value,
                                            operator=operator, reason="Concurrent edit",
                                            expectedVersion=read["version"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        contenders = [pool.submit(save, "editor-a", "20"), pool.submit(save, "editor-b", "30")]
        accepted, rejected = sorted((item.result() for item in contenders), key=lambda item: item[2].status)
    winner, winner_value, saved = accepted
    assert saved.expect()["version"] == 2
    rejected[2].expect(409, 4091)
    current, history, revision = read_write_story(port)
    assert (current["version"], current["value"], revision) == (2, winner_value, initial_revision + 1)
    assert [(row["version"], row["value"], row["operator"]) for row in history] == [
        (2, winner_value, winner), (1, "10", "seed")]
    print(f"Two clients sent v1 saves together. {winner} saved v2/{winner_value}, {rejected[0]} received HTTP 409.",
          flush=True)

    intent = {**SCOPE, "key": WRITE_STORY_NAME, "value": "40", "expectedVersion": 2,
              "operator": "retry-demo", "reason": "Saved before the connection closed"}
    payload = json.dumps(intent).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-API-Key": KEY,
               "Idempotency-Key": "write-safety-save", TRACE: "plan45-original"}
    original = drop(port, payload, headers, forward=True)
    received_by_proxy = original.expect()
    assert (received_by_proxy["version"], original.replayed) == (3, "false")
    current, history, revision = read_write_story(port)
    assert (current["version"], current["value"], revision) == (3, "40", initial_revision + 2)
    assert [row["version"] for row in history] == [3, 2, 1]
    print("Independent reads saw v3/40 after the caller lost the original reply.", flush=True)

    later = post_scoped(port, CONFIGS, key=WRITE_STORY_NAME, value="50", expectedVersion=3,
                        operator="later-editor", reason="Saved a newer value").expect()
    assert later["version"] == 4, later
    before_retry = read_write_story(port)
    assert before_retry[2] == initial_revision + 3
    retry = request(port, "POST", CONFIGS, payload, {**headers, TRACE: "plan45-retry"})
    assert retry.expect() == received_by_proxy and retry.replayed == "true"
    assert retry.trace == "plan45-retry" and retry.trace != original.trace
    assert read_write_story(port) == before_retry

    changed = json.dumps({**intent, "value": "60"}).encode("utf-8")
    different_intent = request(port, "POST", CONFIGS, changed, {**headers, TRACE: "plan45-different-intent"})
    different_intent.expect(409, 4091)
    assert "请求编号已用于不同的写入" in different_intent.body["message"]
    assert read_write_story(port) == before_retry
    print("Original request replayed v3 after v4. A changed value under the same number returned 409.", flush=True)

    search(page, WRITE_STORY_NAME)
    expect(page.locator("#target [data-version]")).to_have_text("v4")
    expect(page.locator("#target [data-value]")).to_have_text("50")
    expect(page.locator("#selected [data-version]")).to_have_text("v3")
    expect(page.locator("#selected [data-value]")).to_have_text("40")
    expect(page.locator("#history strong[data-version]")).to_have_text(["v4", "v3", "v2", "v1"])
    expect(page.locator("#history [data-operator]")).to_have_text([
        "操作人 later-editor", "操作人 retry-demo", f"操作人 {winner}", "操作人 seed"])
    expect(page.locator('#history .history-row[data-version="3"] [data-reason]')).to_have_text(intent["reason"])
    page.get_by_role("button", name="将 v2 设为起始版本").click()
    expect(page.locator("#selected [data-value]")).to_have_text(winner_value)
    expect(page.locator("#target [data-value]")).to_have_text("50")
    print("History page showed exactly four saves, v4 current, v3 from the lost reply, and the v2 winner.", flush=True)
    return before_retry


def check_key_history(page, requests, key, versions, *, scope=MULTI_SCOPE):
    lookup_start = len(requests)
    with page.expect_response(lambda reply: urlsplit(reply.url).path == HISTORY) as event:
        search(page, key)
    reply = event.value
    body = reply.json()
    assert reply.ok and body["code"] == 0, body
    rows = body["data"]
    assert [config_value(row) for row in rows] == versions, rows
    expect(page.locator("#loaded-scope")).to_have_text(
        f'应用 "{scope["app"]}" · 环境 "{scope["env"]}" · 键 "{key}"')
    version, value = versions[0]
    expect(page.locator("#target [data-version]")).to_have_text(f"v{version}")
    expect(page.locator("#target [data-value]")).to_have_text(value)
    expect(page.locator("#history strong[data-version]")).to_have_text([f"v{n}" for n, _ in versions])
    assert_lookup_pairs(requests[lookup_start:], key, 1, scope=scope)
    return rows[0]


def seed_export_walkthrough(save):
    created = save(CONFIGS, value="10", reason="Start with ten records").expect()
    assert config_value(created) == (1, "10")


def confirm_walkthrough_export(child, events, version, limit, stage, source):
    progress = wait_for_watch_progress(child, events, "Watch round ", f"observedRevision={version}, "
                                       f"confirmedCursor={version}, pendingSync=false, source={source}")
    check_export_batch(child, events, stage, {"version": version, "ids": EXPORT_IDS[:limit]})
    return progress


def replay_walkthrough_writes(save, child, events):
    confirm_walkthrough_export(child, events, 1, 10, "Initial export", "etag-304")
    updated = save(CONFIGS, value="20", expectedVersion=1, reason="Allow a larger batch").expect()
    assert config_value(updated) == (2, "20")
    confirm_walkthrough_export(child, events, 2, 20, "Export after save", "http-200")
    restored = save(CONFIGS + "/rollback", targetVersion=1, reason=WALKTHROUGH_REASON).expect()
    assert config_value(restored) == (3, "10")
    confirm_walkthrough_export(child, events, 3, 10, "Export after rollback", "http-200")


@contextmanager
def open_walkthrough_history(browser, port):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    requests, errors = [], []
    page.on("request", lambda req: requests.append((req.method, req.url, req.headers)))
    page.on("pageerror", lambda error: errors.append(str(error)))
    origin = f"http://127.0.0.1:{port}"
    try:
        response = page.goto(origin + "/config-history/index.html")
        assert response.ok, response.status
        page.locator('[name="app"]').fill(WALKTHROUGH_SCOPE["app"])
        page.locator('[name="env"]').fill(WALKTHROUGH_SCOPE["env"])
        yield page, requests
        assert all(method == "GET" and url.startswith(origin + "/") and "x-api-key" not in headers
                   for method, url, headers in requests), requests
        assert not errors, errors
    finally:
        page.close()


def check_walkthrough_history(browser, port, run):
    with open_walkthrough_history(browser, port) as (page, requests):
        latest = check_key_history(page, requests, WALKTHROUGH_KEY, [(3, "10"), (2, "20"), (1, "10")],
                                   scope=WALKTHROUGH_SCOPE)
        assert latest["action"] == "ROLLBACK" and WALKTHROUGH_REASON in latest["reason"], latest
        version_comparison(page, 2, "20", "值不同，版本不同")
        page.get_by_text("逐行差异", exact=True).click()
        expect(page.locator("#diff-lines [data-line-text]")).to_have_text(["20", "10"])
        page.screenshot(path=run / "export-walkthrough-rollback.png", full_page=True)
        page.get_by_role("button", name="将 v1 设为起始版本").click()
        version_comparison(page, 1, "10", "值相同，版本不同")
        assert_lookup_pairs(requests, WALKTHROUGH_KEY, 1, scope=WALKTHROUGH_SCOPE)


def check_export_walkthrough(browser, port, run, java, env):
    walkthrough = run / "export-walkthrough"
    walkthrough.mkdir()
    command = client_command(java, CLIENT_JAR, port, scope=WALKTHROUGH_SCOPE, home=walkthrough)
    save = partial(post_scoped, port, scope=WALKTHROUGH_SCOPE, api_key=WALKTHROUGH_API_KEY, key=WALKTHROUGH_KEY)
    seed_export_walkthrough(save)
    with export_session(command, walkthrough, env, key=WALKTHROUGH_KEY) as (child, events):
        replay_walkthrough_writes(save, child, events)
    check_walkthrough_history(browser, port, run)
    print("PASS: one export client confirmed 1, 2, 3 and exported 10, 15, 10 records. "
          "The same key's history shows the rollback and its original value.", flush=True)


def check_multiple_keys(page, port, run, requests, java, env):
    save = partial(post_scoped, port, scope=MULTI_SCOPE, api_key=MULTI_SCOPE_API_KEY)
    created = save(CONFIGS, key=BATCH_LIMIT, value="10").expect()
    assert config_value(created) == (1, "10"), created
    save(FEATURES, name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
    page.locator('[name="app"]').fill(MULTI_SCOPE["app"])
    page.locator('[name="env"]').fill(MULTI_SCOPE["env"])

    client_home = run / "multi-key-client"
    client_home.mkdir()
    isolated_jar = client_home / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, isolated_jar)
    command = client_command(java, isolated_jar, port, scope=MULTI_SCOPE)
    command.extend(("--demo.watch.enabled=true", "--demo.watch.rounds=5", "--demo.watch.timeoutSeconds=30"))
    versions = {BATCH_LIMIT: [(1, "10")], NOTICE_MODE: []}
    scope_url = urlencode(MULTI_SCOPE)

    def check_revision(child, revision):
        expected = sorted((key, *history[0]) for key, history in versions.items() if history)
        source = wait_for_confirmed_round(child, port, revision, expected, rounds=5, wait_for_next=revision < 5)
        assert source == ("etag-304" if revision == 1 else "http-200"), source
        current = request(port, "GET", f"{CONFIGS}?{scope_url}").expect()
        assert [(row["key"], *config_value(row)) for row in current] == expected, current
        for key, history in versions.items():
            if history:
                check_key_history(page, requests, key, history)
        return expected

    reason = "Restore the original batch limit"
    edits = (
        (NOTICE_MODE, CONFIGS, {"value": "normal"}, (1, "normal")),
        (BATCH_LIMIT, CONFIGS, {"value": "20", "expectedVersion": 1}, (2, "20")),
        (NOTICE_MODE, CONFIGS, {"value": "compact", "expectedVersion": 1}, (2, "compact")),
        (BATCH_LIMIT, CONFIGS + "/rollback", {"targetVersion": 1, "reason": reason}, (3, "10")),
    )
    log = run / "client-multi-key.log"
    with LoggedProcess(command, log, stage="multi-key configuration Watch", cwd=run, env=env, stop_timeout=10) as child:
        last_snapshot = check_revision(child, 1)
        for revision, (key, path, intent, expected_value) in enumerate(edits, start=2):
            saved = save(path, key=key, **intent).expect()
            assert (saved["key"], *config_value(saved)) == (key, *expected_value), saved
            versions[key].insert(0, expected_value)
            last_snapshot = check_revision(child, revision)
        assert child.wait(15) == 0, log
    summary = log.read_text(encoding="utf-8", errors="replace")
    assert "Watch ended: reason=completed, observedRevision=5, confirmedCursor=5, pendingSync=false" in summary, log
    assert pending_waiters(port) == 0, "The CLI left a pending Watch request"

    cached, = json.loads((client_home / CACHE_FILE).read_text(encoding="utf-8")).values()
    cached_rows = json.loads(cached["body"])["data"]
    assert [(row["key"], *config_value(row)) for row in cached_rows] == last_snapshot, cached_rows
    expect(page.locator("#selected [data-value]")).to_have_text("normal")
    latest_limit = check_key_history(page, requests, BATCH_LIMIT, versions[BATCH_LIMIT])
    assert latest_limit["action"] == "ROLLBACK" and reason in latest_limit["reason"], latest_limit
    expect(page.locator("#history [data-reason]").first).to_contain_text(reason)
    expect(page.locator("#selected [data-value]")).to_have_text("20")
    page.get_by_role("button", name="将 v1 设为起始版本").click()
    expect(page.locator("#selected [data-version]")).to_have_text("v1")
    expect(page.locator("#selected [data-value]")).to_have_text("10")
    expect(page.locator("#comparison-status")).to_contain_text("值相同，版本不同")
    print("Multi-key check: CLI, HTTP and history page agreed through revision 5. "
          "The cache holds batch.limit v3/10 and notice.mode v2/compact.", flush=True)


def run_browser(browser, port, run, rows, history, java, env):
    origin = f"http://127.0.0.1:{port}"
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    requests, page_errors = [], []
    page.on("request", lambda req: requests.append((req.method, req.url, req.headers)))
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    response = page.goto(origin + "/config-history/index.html")
    assert response.ok, response.status
    page.locator('[name="app"]').fill(SCOPE["app"])
    page.locator('[name="env"]').fill(SCOPE["env"])
    lookup_start = len(requests)
    search(page, CONFIG_NAME, from_keyboard=True)
    version_comparison(page, 2, "20", "值不同，版本不同")
    assert_lookup_pairs(requests[lookup_start:], CONFIG_NAME, 1)
    expect(page.locator("#target [data-version]")).to_have_text("v3")
    expect(page.locator("#history strong[data-version]")).to_have_text(["v3", "v2", "v1"])
    expect(page.locator("#history .history-row").first).to_contain_text("回滚")
    expect(page.locator("#history [data-reason]").first).to_contain_text("恢复初始上限")
    expect(page.locator("#selected [data-description]")).to_have_text("导出上限 <preview>")
    expect(page.locator("#selected preview")).to_have_count(0)
    page.screenshot(path=run / "history-desktop.png")
    first_version = page.get_by_role("button", name="将 v1 设为起始版本")
    second_version = page.get_by_role("button", name="将 v2 设为起始版本")
    latest_version = page.get_by_role("button", name="将 v3 设为起始版本")
    expect(second_version).to_have_attribute("aria-pressed", "true")

    page.locator("#history").focus()
    page.keyboard.press("Tab")
    expect(latest_version).to_be_focused()
    page.keyboard.press("Enter")
    expect(latest_version).to_be_focused()
    expect(latest_version).to_have_attribute("aria-pressed", "true")
    version_comparison(page, 3, "10", "值相同，同一版本")

    first_version.click()
    expect(page.locator("#version")).to_have_value("1")
    expect(first_version).to_have_attribute("aria-pressed", "true")
    expect(latest_version).to_have_attribute("aria-pressed", "false")
    version_comparison(page, 1, "10", "值相同，版本不同")

    page.locator("#version").select_option("2")
    version_comparison(page, 2, "20", "值不同，版本不同")
    expect(second_version).to_have_attribute("aria-pressed", "true")
    expect(first_version).to_have_attribute("aria-pressed", "false")
    assert_lookup_pairs(requests[lookup_start:], CONFIG_NAME, 1)
    print("Desktop 1440x900: click, keyboard and selector agree without another HTTP request.", flush=True)

    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    selected_box = page.locator("#selected").bounding_box()
    target_box = page.locator("#target").bounding_box()
    assert selected_box["y"] + selected_box["height"] <= target_box["y"], (selected_box, target_box)
    version_box = first_version.bounding_box()
    assert version_box and version_box["width"] >= 44 and version_box["height"] >= 44, version_box
    page.screenshot(path=run / "history-narrow.png", full_page=True)
    print("Narrow 390x844: stacked comparisons and no page-level horizontal overflow.", flush=True)

    search(page, " export/限额+% ")
    expect(page.locator("#lookup-status")).to_contain_text("请核对键名的大小写和首尾空格")
    expect(page.locator("#results")).to_be_hidden()

    page.locator('[name="env"]').fill("unseeded")
    search(page, CONFIG_NAME)
    expect(page.locator("#lookup-status")).to_contain_text("请核对应用和环境")
    expect(page.locator("#results")).to_be_hidden()
    page.locator('[name="env"]').fill(SCOPE["env"])

    page.context.set_offline(True)
    try:
        search(page, CONFIG_NAME)
        expect(page.locator("#lookup-status")).to_contain_text("请确认本机服务已启动")
        expect(page.locator("#results")).to_be_hidden()
    finally:
        page.context.set_offline(False)
    search(page, CONFIG_NAME)
    version_comparison(page, 2, "20", "值不同，版本不同")
    expect(page.locator("#lookup-status")).to_be_empty()
    print("Missing key, empty scope and a disconnected page showed distinct messages. Repeating the lookup recovered.",
          flush=True)

    page.locator("#version").select_option("1")
    page.locator("#target-version").select_option("2")
    page.context.set_offline(True)
    try:
        check_disconnected_lookup(page, requests, CONFIG_NAME)
        check_disconnected_lookup(page, requests, CONFIG_NAME)
        expect(page.locator("#target [data-value]")).to_have_text("20")
        page.locator("#target-version").select_option("")
        expect(page.locator("#target-title")).to_have_text("上次读取的当前版本")

        search(page, CONFIG_NAME.lower())
        expect(page.locator("#lookup-status")).to_contain_text("无法连接配置中心")
        expect(page.locator("#lookup-status")).not_to_contain_text("上次成功查询")
        expect(page.locator("#results")).to_be_hidden()
    finally:
        page.context.set_offline(False)

    search(page, CONFIG_NAME)
    expect(page.locator("#results")).to_be_visible()
    expect(page.locator("#target-title")).to_have_text("当前版本")
    expect(page.locator("#lookup-status")).to_be_empty()
    print("A same-key disconnect kept the last comparison and its selections. Changing keys hid it; retry restored current labels.",
          flush=True)

    page.route("**/api/configs/history?*", lambda route: route.fulfill(
        status=503, headers={"X-Trace-Id": "plan30-read"}, content_type="application/json",
        body=json.dumps({"code": 5000, "message": "暂时无法读取历史"})))
    lookup_start = len(requests)
    search(page, CONFIG_NAME)
    expect(page.locator("#lookup-status")).to_contain_text("HTTP 503，追踪号 plan30-read")
    expect(page.locator("#results")).to_be_hidden()
    assert_lookup_pairs(requests[lookup_start:], CONFIG_NAME, 1)
    page.unroute_all()

    mismatched = [{**row, "description": "inconsistent description"} for row in rows]
    page.route("**/api/configs?*", lambda route: fulfill_rows(route, mismatched))
    lookup_start = len(requests)
    search(page, CONFIG_NAME)
    expect(page.locator("#lookup-status")).to_contain_text("当前配置与最新历史未对齐，请重新查询")
    expect(page.locator("#results")).to_be_hidden()
    assert_lookup_pairs(requests[lookup_start:], CONFIG_NAME, 2)
    page.unroute_all()
    print("A persistent description mismatch stopped after two GET pairs. The HTTP 503 used one pair.", flush=True)

    lookup_start = len(requests)
    lookup_across_write(page, port)
    expect(page.locator("#results")).to_be_visible()
    expect(page.locator("#target [data-version]")).to_have_text("v2")
    expect(page.locator("#target [data-value]")).to_have_text("20")
    expect(page.locator("#selected [data-value]")).to_have_text("10")
    expect(page.locator("#history strong[data-version]")).to_have_text(["v2", "v1"])
    expect(page.locator("#lookup-status")).to_be_empty()
    assert_lookup_pairs(requests[lookup_start:], RACE_NAME, 2)
    print("One lookup repaired the mismatch with one additional GET pair and showed v2/20 with history v2 and v1.", flush=True)

    check_overlapping_searches(page)
    check_overlapping_searches(page, mismatched)
    compare_long_versions(page, rows, history)
    search(page, CONFIG_NAME)
    version_comparison(page, 2, "20", "值不同，版本不同")
    check_paginated_history(page, port, run, requests)
    check_value_diff(page, port, run)
    check_write_story(page, port)
    check_multiple_keys(page, port, run, requests, java, env)
    assert not page_errors, page_errors
    assert requests and all(method == "GET" and url.startswith(origin + "/") and "x-api-key" not in headers
                            for method, url, headers in requests), requests
    history_queries = [parse_qs(urlsplit(url).query) for _, url, _ in requests if urlsplit(url).path == HISTORY]
    assert {**{name: [value] for name, value in SCOPE.items()}, "key": [CONFIG_NAME], "limit": ["50"]} in history_queries
    print("PASS: page requests used loopback GET and preserved the exact query name.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("chromium", "msedge", "webkit"), default="chromium")
    parser.add_argument("--walkthrough", action="store_true", help="run only the shared history and export demo")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    assert JAR.is_file(), "Build the server JAR with the Maven Wrapper first."
    assert CLIENT_JAR.is_file(), "Build the client JAR with the Maven Wrapper first."
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="config-history-", dir=target))
    print(f"Logs and screenshots: {run}", flush=True)
    for label, path in (("Server", JAR), ("Client", CLIENT_JAR)):
        with path.open("rb") as artifact:
            print(f"{label} JAR SHA-256: {hashlib.file_digest(artifact, 'sha256').hexdigest()}", flush=True)
    java = resolve_java()
    multi_scope_options = (f"--security.api-keys[1].key={MULTI_SCOPE_API_KEY}",
                           f"--security.api-keys[1].app={MULTI_SCOPE['app']}",
                           f"--security.api-keys[1].env={MULTI_SCOPE['env']}",
                           f"--security.api-keys[2].key={WALKTHROUGH_API_KEY}",
                           f"--security.api-keys[2].app={WALKTHROUGH_SCOPE['app']}",
                           f"--security.api-keys[2].env={WALKTHROUGH_SCOPE['env']}")
    with sync_playwright() as playwright, serve_local_h2(java, run, *multi_scope_options) as (port, env):
        engine = playwright.webkit if args.browser == "webkit" else playwright.chromium
        options = {"channel": "msedge"} if args.browser == "msedge" else {}
        with engine.launch(**options) as browser:
            print(f"Browser: {args.browser} {browser.version}", flush=True)
            check_export_walkthrough(browser, port, run, java, env)
            if not args.walkthrough:
                rows, history = seed_history(port)
                run_browser(browser, port, run, rows, history, java, env)


if __name__ == "__main__":
    main()
