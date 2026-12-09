import json

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.browser


def test_preflight_snapshot_lock_retry_and_blocked(admin_page, admin_server):
    page = admin_page
    pending = []
    page.route('**/api/print-workspace/preflight/checks', lambda route: pending.append(route))
    page.goto(admin_server['base_url'] + '/admin/recipes/print', wait_until='domcontentloaded')
    page.locator('#pf-asset').fill('a' * 64)
    page.locator('#pf-width').fill('100')
    page.locator('#pf-height').fill('200')
    page.locator('#pf-open').click()
    page.evaluate("document.querySelector('#pf-width').value = '333'")
    page.locator('#pf-confirm').click()
    expect(page.locator('#pf-confirm')).to_be_disabled()
    assert len(pending) == 1
    assert json.loads(pending[0].request.post_data)['widthMm'] == 100
    page.locator('#pf-confirm').evaluate('(el) => el.click()')
    assert len(pending) == 1
    pending.pop().abort()
    expect(page.locator('#pf-result')).to_contain_text('錯誤')
    expect(page.locator('#pf-confirm')).to_be_enabled()
    page.locator('#pf-confirm').click()
    assert len(pending) == 1
    pending.pop().fulfill(json={'printReady': True, 'ok': False, 'blockers': ['BLOCKED_PLACEMENT', '<img src=x onerror=alert(1)>'], 'dpi': 300, 'dpiLabel': 'CONFIG', 'printPreflight': 'PARTIAL', 'artworkPreflight': {'ok': True}})
    expect(page.locator('#pf-result')).to_contain_text('不可送印')
    expect(page.locator('#pf-result')).to_contain_text('PARTIAL')
    assert page.locator('#pf-result img').count() == 0
    page.locator('#pf-open').click()
    assert page.locator('#pf-dialog').evaluate('(el) => el.returnValue') == ''
