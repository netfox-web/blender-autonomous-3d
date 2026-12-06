import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.browser


def test_lifestyle_panel_text_and_network_failure(admin_page, admin_server):
    page = admin_page
    def handler(route):
        if route.request.method == 'POST':
            route.abort()
        else:
            route.fulfill(json={'items': [{'briefId': '<img src=x>', 'status': 'BLOCKED',
                                          'qaStatus': 'REJECT_PRODUCT_DRIFT', 'truthLabel': 'MOCK'}]})
    page.route('**/api/readiness/lifestyle-fixtures/requests', handler)
    page.goto(admin_server['base_url'] + '/admin/readiness')
    expect(page.locator('#lf-list')).to_contain_text('REJECT_PRODUCT_DRIFT')
    assert page.locator('#lf-list img').count() == 0
    page.locator('#lf-pack').fill('pack')
    page.locator('#lf-key').fill('once')
    page.locator('#lf-submit').click()
    expect(page.locator('#lf-status')).to_contain_text('失敗')
    expect(page.locator('#lf-submit')).to_be_enabled()
