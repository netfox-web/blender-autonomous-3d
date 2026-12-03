"""Catalog confirmation pins tenant and inputs and fits a narrow viewport."""
import pytest

pytestmark = pytest.mark.browser


def test_catalog_confirmation(admin_page, admin_server):
    page = admin_page
    page.set_viewport_size({'width': 400, 'height': 800})
    requests = []

    def route_handler(route):
        requests.append((route.request.post_data_json, route.request.headers['x-tenant-id']))
        route.fulfill(status=200, json={'skuId': 'created', 'status': 'DRAFT'})

    page.route('**/api/readiness/catalog/skus', route_handler)
    page.goto(admin_server['base_url'] + '/admin/readiness')
    catalog = page.locator('#rd-catalog')
    catalog.get_by_placeholder('來源 ID').fill('original')
    catalog.get_by_text('建立 SKU 草稿').click()
    assert 'original' in catalog.locator('dialog pre').inner_text()
    page.locator('#rd-tenant').evaluate("el => { el.value = 'changed'; }")
    catalog.get_by_placeholder('來源 ID').evaluate("el => { el.value = 'changed'; }")
    catalog.get_by_text('確認', exact=True).click()
    catalog.locator('dialog').wait_for(state='hidden')
    assert requests == [({'source': 'kd', 'sourceId': 'original'}, 'sonaqueen-home')]
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')


def test_catalog_network_failure_is_reported(admin_page, admin_server):
    page = admin_page
    page.route('**/api/readiness/catalog/skus', lambda route: route.abort())
    page.goto(admin_server['base_url'] + '/admin/readiness')
    catalog = page.locator('#rd-catalog')
    catalog.get_by_placeholder('來源 ID').fill('example')
    catalog.get_by_text('建立 SKU 草稿').click()
    catalog.get_by_text('確認', exact=True).click()
    catalog.locator('dialog [role=alert]').get_by_text('失敗：', exact=False).wait_for()
    assert catalog.locator('dialog').is_visible()
    assert catalog.get_by_text('確認', exact=True).is_enabled()
