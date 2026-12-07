"""Offline UI checks for operation confirmations and untrusted data."""
import json
from typing import Any

import pytest
from playwright.sync_api import Page, Route, expect

pytestmark = pytest.mark.browser


def test_ops_snapshot_and_safe_output(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    page.set_viewport_size({'width': 400, 'height': 800})
    seen = []
    malicious = '<img src=x onerror=alert(1)>'

    def intercept(route: Route) -> None:
        seen.append(route.request.post_data_json or {})
        route.fulfill(status=200, content_type='application/json', body=json.dumps({'truthLabel': 'FIXTURE', 'reason': malicious}))

    page.route('**/api/prototypes/units/*/decisions', intercept)
    page.goto(admin_server['base_url'] + '/admin/prototypes', wait_until='domcontentloaded')
    page.locator('#ops-unit').fill('unit')
    page.locator('#proto-operator').fill('operator')
    page.locator('#proto-shift').fill('shift')
    page.locator('#ops-key').fill('key')
    page.locator('#ops-reason').fill(malicious)
    page.locator('[data-ops="decision"]').click()
    expect(page.locator('#ops-summary')).to_contain_text(malicious)
    assert page.locator('[data-ops="decision"]').is_disabled()
    page.evaluate("document.getElementById('ops-reason').value = 'changed'")
    page.locator('#ops-submit').click()
    expect(page.locator('#ops-result')).to_contain_text(malicious)
    assert seen[0]['reason'] == malicious
    assert page.locator('#ops-result img').count() == 0
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')


def test_ops_in_flight_and_network_failure(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    page.goto(admin_server['base_url'] + '/admin/prototypes', wait_until='domcontentloaded')
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = (url, options) => String(url).includes('/decisions')
        ? new Promise((resolve, reject) => { window.rejectOps = reject; })
        : original(url, options);
    }""")
    page.locator('#ops-unit').fill('unit')
    page.locator('#ops-reason').fill('reason')
    page.locator('[data-ops="decision"]').click()
    page.locator('#ops-submit').click()
    expect(page.locator('#ops-submit')).to_be_disabled()
    expect(page.locator('#ops-cancel')).to_be_disabled()
    expect(page.locator('[data-ops="decision"]')).to_be_disabled()
    page.evaluate("window.rejectOps(new Error('offline'))")
    expect(page.locator('#ops-status')).to_contain_text('offline')
    expect(page.locator('[data-ops="decision"]')).to_be_enabled()
