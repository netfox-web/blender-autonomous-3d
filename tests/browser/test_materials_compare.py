"""Comparison panel behavior with the real application and a narrow viewport."""
import pytest

pytestmark = pytest.mark.browser


def test_comparison_panel(admin_page, admin_server):
    page = admin_page
    page.set_viewport_size({'width': 400, 'height': 800})
    page.goto(admin_server['base_url'] + '/admin/materials', wait_until='domcontentloaded')
    page.get_by_text('守恆：正常', exact=False).wait_for()
    page.locator('#tab-nesting').click()
    page.get_by_label('板件 JSON').fill('[{"length":600,"width":400}]')
    with page.expect_response(lambda r: '/api/nesting/comparisons' in r.url and r.request.method == 'POST') as response:
        page.get_by_role('button', name='比較', exact=True).click()
    assert response.value.status == 200
    page.get_by_text('設定雜湊：', exact=False).wait_for()
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    page.route('**/api/nesting/comparisons', lambda route: route.abort())
    page.get_by_role('button', name='比較', exact=True).click()
    page.get_by_text('比較失敗：', exact=False).wait_for()
    assert page.get_by_role('button', name='比較', exact=True).is_enabled()


def test_comparison_response_discarded_after_tenant_change(admin_page, admin_server):
    page = admin_page
    page.goto(admin_server['base_url'] + '/admin/materials', wait_until='domcontentloaded')
    page.locator('#tab-nesting').click()
    page.evaluate('''() => {
      const original = window.fetch;
      window.fetch = (url, options) => url === '/api/nesting/comparisons'
        ? new Promise(resolve => { window.resolveComparison = resolve; })
        : original(url, options);
    }''')
    button = page.get_by_role('button', name='比較', exact=True)
    button.click()
    assert button.is_disabled()
    page.locator('#mt-tenant').fill('another-tenant')
    page.evaluate('''() => window.resolveComparison({ok: true, json: () => Promise.resolve({
      baseline: {sheetCount: 2}, v3: {sheetCount: 1, scored: {veto: false}}, configHash: 'old'
    })})''')
    page.get_by_text('租戶已變更，請重新比較').wait_for()
    assert button.is_enabled()
    assert page.get_by_text('V3 使用較少板材').count() == 0


def test_failure_and_fallback_are_not_presented_as_success(admin_page, admin_server):
    page = admin_page
    page.route('**/api/materials/conservation', lambda route: route.fulfill(json={'ok': False, 'lots': []}))
    page.route('**/api/nesting/comparisons', lambda route: route.fulfill(json={
        'baseline': {'sheetCount': 1},
        'v3': {'sheetCount': 2, 'fallbackToBaseline': True, 'scored': {'veto': False}},
        'configHash': 'example',
    }))
    page.goto(admin_server['base_url'] + '/admin/materials', wait_until='domcontentloaded')
    page.get_by_text('不守恆：請檢查材料批次').wait_for()
    page.locator('#tab-nesting').click()
    page.get_by_role('button', name='比較', exact=True).click()
    page.get_by_text('不可判定 V3 較優', exact=False).wait_for()
    assert page.get_by_text('V3 使用較少板材').count() == 0
