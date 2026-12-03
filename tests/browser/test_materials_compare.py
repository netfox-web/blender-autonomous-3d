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
