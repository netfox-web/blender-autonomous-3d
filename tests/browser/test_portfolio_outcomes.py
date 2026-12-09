"""Portfolio outcome panel: confirm snapshot, in-flight lock, unverified market."""

from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from playwright.sync_api import Page, Route, expect

from tests.browser.conftest import assert_markup_inert
from tests.browser.test_admin_post_flows import _click_anyway, _goto, _release

OUTCOME_PAGE = 50

pytestmark = pytest.mark.browser

XSS = "<img src=x onerror=window.__fox3dXss=1>"


def _open_outcome_dialog(page: Page, *, key: str = "idem-1", text: str = '[{"skuId":"sku-1"}]') -> None:
    page.locator("#po-outcome-key").fill(key)
    page.locator("#po-outcome-source").select_option("FIXTURE")
    page.locator("#po-outcome-format").select_option("json")
    page.locator("#po-outcome-text").fill(text)
    page.locator("#po-outcome-window").fill("week")
    page.locator("#po-outcome-submit").click()
    page.wait_for_function("() => document.getElementById('po-outcomes-dialog').open")


def test_portfolio_outcomes_panel_confirms_and_keeps_market_unverified(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    page.set_viewport_size({"width": 400, "height": 800})
    _goto(page, admin_server["base_url"], "/admin/portfolio", "#po-outcomes")
    expect(page.locator("#po-outcomes")).to_be_visible()
    assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
    page.evaluate(
        """() => {
          const dlg = document.getElementById('po-outcomes-dialog');
          dlg.returnValue = 'ok';
          const orig = dlg.showModal.bind(dlg);
          dlg.showModal = function () {
            window.__poReturnValueAtShow = dlg.returnValue;
            return orig();
          };
        }"""
    )
    _open_outcome_dialog(page, key="snap-key", text=json.dumps([{"skuId": XSS}], ensure_ascii=False))
    assert page.evaluate("() => window.__poReturnValueAtShow") == ""
    snap = page.locator("#po-outcomes-snap").inner_text()
    assert "idempotencyKey=snap-key" in snap
    assert "source=FIXTURE" in snap
    assert page.evaluate("() => document.getElementById('po-outcome-key').readOnly") is True
    page.evaluate("() => { document.getElementById('po-outcome-key').value = 'changed-after-lock'; }")
    assert "snap-key" in page.locator("#po-outcomes-snap").inner_text()
    with page.expect_response(lambda response: response.url.endswith("/api/pages/portfolio/outcomes") and response.request.method == "POST") as captured:
        page.locator("#po-outcomes-ok").click()
    posted = captured.value.request.post_data_json
    assert isinstance(posted, dict)
    assert posted["idempotencyKey"] == "snap-key"
    expect(page.locator("#po-outcome-status")).to_contain_text("MARKET_UNVERIFIED")
    expect(page.locator("#po-outcome-status")).to_contain_text("需求為估計值")
    status = page.locator("#po-outcome-status").inner_text()
    assert "市場已驗證" not in status
    assert "需求為真實" not in status
    assert status.count("MARKET_UNVERIFIED") == 1
    expect(page.locator("#po-outcome-list")).to_contain_text(XSS)
    assert_markup_inert(page)


def test_outcome_cancel_and_network_error_and_inflight_lock(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    pending: list[Any] = []

    def handle(route: Any) -> None:
        if route.request.method == "POST" and route.request.url.endswith("/api/pages/portfolio/outcomes"):
            pending.append(route)
            return
        route.continue_()

    page.route("**/api/pages/portfolio/outcomes", handle)
    _goto(page, admin_server["base_url"], "/admin/portfolio", "#po-outcome-submit")
    _open_outcome_dialog(page, key="cancel-key")
    page.locator("#po-outcomes-cancel").click()
    page.wait_for_function("() => !document.getElementById('po-outcomes-dialog').open")
    assert pending == []

    page.unroute("**/api/pages/portfolio/outcomes")
    page.route("**/api/pages/portfolio/outcomes", lambda route: route.abort())
    _open_outcome_dialog(page, key="net-key")
    page.locator("#po-outcomes-ok").click()
    expect(page.locator("#po-outcomes-dialog-error")).to_contain_text("網路錯誤")
    expect(page.locator("#po-outcomes-ok")).to_be_enabled()
    assert "已匯入" not in page.locator("#po-outcome-status").inner_text()
    page.locator("#po-outcomes-cancel").click()

    page.unroute("**/api/pages/portfolio/outcomes")
    pending.clear()
    page.route("**/api/pages/portfolio/outcomes**", handle)
    _open_outcome_dialog(page, key="flight-key")
    page.locator("#po-outcomes-ok").click()
    page.wait_for_function("() => document.getElementById('po-outcomes-ok').disabled")
    _click_anyway(page, "po-outcomes-ok")
    assert len(pending) == 1
    page.evaluate(
        """() => {
          const el = document.getElementById('po-tenant');
          el.readOnly = false;
          el.value = 'other-tenant';
          el.dispatchEvent(new Event('input', { bubbles: true }));
        }"""
    )
    _release(pending, {"importId": "stale", "market": "VERIFIED", "demandReal": True, "rows": []})
    page.wait_for_function("() => !document.getElementById('po-outcomes-ok').disabled")
    assert "已匯入" not in page.locator("#po-outcome-status").inner_text()
    assert "stale" not in page.locator("#po-outcome-list").inner_text()
    assert "市場已驗證" not in page.locator("#po-outcome-list").inner_text()


def test_rank_and_substitution_panels_show_unverified_labels(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    _goto(page, admin_server["base_url"], "/admin/portfolio", "#po-eng-rank")
    page.locator("#po-eng-rank").click()
    page.wait_for_function("() => document.getElementById('po-outcomes-dialog').open")
    assert "portfolioId=" in page.locator("#po-outcomes-snap").inner_text()
    with page.expect_response(lambda response: response.url.endswith("/api/pages/portfolio/rankings") and response.request.method == "POST") as ranked:
        page.locator("#po-outcomes-ok").click()
    body = ranked.value.json()
    assert body["market"] == "MARKET_UNVERIFIED"
    assert body["demandReal"] is False
    expect(page.locator("#po-eng-result")).to_contain_text("MARKET_UNVERIFIED")
    if body["ranked"]:
        expect(page.locator("#po-eng-result")).to_contain_text(body["ranked"][0]["rankSource"])
    else:
        expect(page.locator("#po-eng-result")).to_contain_text("rankSource ENGINEERING_MATERIAL_ONLY")
    assert "市場已驗證" not in page.locator("#po-eng-status").inner_text()

    page.locator("#po-sub-material").fill(XSS)
    page.locator("#po-sub-thickness").fill("18")
    page.locator("#po-sub-submit").click()
    page.wait_for_function("() => document.getElementById('po-outcomes-dialog').open")
    assert page.evaluate("() => document.getElementById('po-sub-material').readOnly") is True
    with page.expect_response(lambda response: response.url.endswith("/api/pages/portfolio/substitutions") and response.request.method == "POST") as subs:
        page.locator("#po-outcomes-ok").click()
    payload = subs.value.json()
    assert isinstance(payload, dict)
    assert payload["autoSwapForbidden"] is True
    expect(page.locator("#po-sub-result")).to_contain_text("不可自動換料")
    expect(page.locator("#po-sub-result")).to_contain_text(XSS)
    expect(page.locator("#po-sub-result")).to_contain_text("MARKET_UNVERIFIED")
    assert_markup_inert(page)
    posted = subs.value.request.post_data_json
    assert isinstance(posted, dict)
    assert posted["material"] == XSS


def _outcome_offsets(urls: list[str]) -> list[str]:
    found: list[str] = []
    for url in urls:
        if "/api/pages/portfolio/outcomes" not in url:
            continue
        query = parse_qs(urlparse(url).query)
        if "offset" in query:
            found.append(query["offset"][0])
    return found


def _seed_outcome_page(base: str, token: str) -> tuple[str, str]:
    headers = {"X-Tenant-Id": "sonaqueen-home"}
    with httpx.Client(base_url=base, timeout=10.0) as client:
        for index in range(OUTCOME_PAGE + 1):
            response = client.post(
                "/api/pages/portfolio/outcomes",
                headers=headers,
                json={
                    "idempotencyKey": f"{token}-{index}",
                    "source": "FIXTURE",
                    "format": "json",
                    "text": json.dumps([{"skuId": f"{token}-{index:02d}"}]),
                    "window": "week",
                },
            )
            assert response.status_code == 200, response.text
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            listed = client.get(
                "/api/pages/portfolio/outcomes",
                headers=headers,
                params={"offset": offset, "limit": 100},
            )
            assert listed.status_code == 200, listed.text
            body = listed.json()
            page = body["items"]
            assert isinstance(page, list)
            rows.extend(page)
            offset += len(page)
            if not page or offset >= body["total"]:
                break
    assert len(rows) >= OUTCOME_PAGE + 1
    newest = rows[-1]["rows"][0]["skuId"]
    older = rows[-(OUTCOME_PAGE + 1)]["rows"][0]["skuId"]
    assert isinstance(newest, str) and isinstance(older, str)
    assert newest != older
    return newest, older


def test_outcome_pages_reach_past_the_first_page_and_a_new_import(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    base = admin_server["base_url"]
    token = "p1200-" + uuid.uuid4().hex[:8]
    newest, older = _seed_outcome_page(base, token)
    gets: list[str] = []

    def remember(response: Any) -> None:
        if response.request.method == "GET" and "/api/pages/portfolio/outcomes" in response.url:
            gets.append(response.url)

    page.on("response", remember)
    _goto(page, base, "/admin/portfolio", "#po-outcome-pager")
    expect(page.locator("#po-outcome-list")).to_contain_text(newest)
    expect(page.locator("#po-outcome-list")).not_to_contain_text(older)
    expect(page.locator("#po-outcome-page")).to_contain_text("共")
    expect(page.locator("#po-outcome-next")).to_be_disabled()
    expect(page.locator("#po-outcome-prev")).to_be_enabled()
    offsets = _outcome_offsets(gets)
    assert "0" in offsets
    assert any(item != "0" for item in offsets)

    page.locator("#po-outcome-prev").click()
    expect(page.locator("#po-outcome-list")).to_contain_text(older)
    expect(page.locator("#po-outcome-list")).not_to_contain_text(newest)
    expect(page.locator("#po-outcome-next")).to_be_enabled()

    pending: list[Route] = []

    def hold_gets(route: Route) -> None:
        if route.request.method == "GET" and "/api/pages/portfolio/outcomes" in route.request.url:
            pending.append(route)
            return
        route.continue_()

    page.route("**/api/pages/portfolio/outcomes**", hold_gets)
    page.locator("#po-outcome-next").click()
    page.wait_for_function("() => document.getElementById('po-outcome-next').disabled")
    _click_anyway(page, "po-outcome-next")
    assert len(pending) == 1
    held = pending[0]
    fetched = httpx.get(held.request.url, headers={"X-Tenant-Id": "sonaqueen-home"}, timeout=10.0)
    assert fetched.status_code == 200, fetched.text
    held.fulfill(status=200, content_type="application/json", body=fetched.text)
    page.unroute("**/api/pages/portfolio/outcomes**")
    expect(page.locator("#po-outcome-list")).to_contain_text(newest)
    expect(page.locator("#po-outcome-list")).not_to_contain_text(older)
    expect(page.locator("#po-outcome-next")).to_be_disabled()

    fresh = "<img src=x onerror=window.__fox3dXss=1>"
    _open_outcome_dialog(page, key=token + "-fresh", text=json.dumps([{"skuId": fresh}], ensure_ascii=False))
    page.locator("#po-outcomes-ok").click()
    expect(page.locator("#po-outcome-list")).to_contain_text(fresh)
    expect(page.locator("#po-outcome-list")).not_to_contain_text(older)
    expect(page.locator("#po-outcome-status")).to_contain_text("已匯入")
    expect(page.locator("#po-outcome-next")).to_be_disabled()
    assert_markup_inert(page)

    label = page.locator("#po-outcome-page").inner_text()

    def abort_gets(route: Route) -> None:
        if route.request.method == "GET" and "/api/pages/portfolio/outcomes" in route.request.url:
            route.abort()
            return
        route.continue_()

    page.route("**/api/pages/portfolio/outcomes**", abort_gets)
    page.locator("#po-outcome-prev").click()
    expect(page.locator("#po-outcome-status")).to_contain_text("網路錯誤")
    assert "ok" not in (page.locator("#po-outcome-status").get_attribute("class") or "").split()
    assert "已匯入" not in page.locator("#po-outcome-status").inner_text()
    expect(page.locator("#po-outcome-list")).to_contain_text(fresh)
    assert page.locator("#po-outcome-page").inner_text() == label
    expect(page.locator("#po-outcome-prev")).to_be_enabled()
    expect(page.locator("#po-outcome-next")).to_be_disabled()
