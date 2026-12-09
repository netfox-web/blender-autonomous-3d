"""Portfolio outcome panel: confirm snapshot, in-flight lock, unverified market."""

from __future__ import annotations

import json
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests.browser.conftest import assert_markup_inert
from tests.browser.test_admin_post_flows import _click_anyway, _goto, _release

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
