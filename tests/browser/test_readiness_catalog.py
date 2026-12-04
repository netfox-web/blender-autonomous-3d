"""Catalog confirmation pins tenant and inputs and fits a narrow viewport."""
import pytest

pytestmark = pytest.mark.browser


def test_catalog_confirmation(admin_page, admin_server):
    page = admin_page
    page.set_viewport_size({'width': 400, 'height': 800})
    requests = []

    def route_handler(route):
        if route.request.method == 'GET':
            route.fulfill(status=200, json={'items': []})
            return
        requests.append((route.request.post_data_json, route.request.headers['x-tenant-id']))
        route.fulfill(status=200, json={'skuId': 'created', 'status': 'DRAFT'})

    page.route('**/api/readiness/catalog/skus', route_handler)
    page.route('**/api/readiness/catalog/releases', lambda route: route.fulfill(status=200, json={'items': []}))
    page.goto(admin_server['base_url'] + '/admin/readiness')
    catalog = page.locator('#catalog')
    catalog.get_by_placeholder('來源 ID').fill('original')
    catalog.get_by_role('button', name='建立 SKU 草稿').click()
    assert 'original' in catalog.locator('dialog pre').inner_text()
    page.locator('#rd-tenant').evaluate("el => { el.value = 'changed'; }")
    catalog.get_by_placeholder('來源 ID').evaluate("el => { el.value = 'changed'; }")
    catalog.get_by_text('確認', exact=True).click()
    catalog.locator('dialog').wait_for(state='hidden')
    assert requests == [({'source': 'kd', 'sourceId': 'original'}, 'sonaqueen-home')]
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')


def test_catalog_network_failure_is_reported(admin_page, admin_server):
    page = admin_page
    def abort_post(route):
        if route.request.method == 'POST':
            route.abort()
        else:
            route.fulfill(status=200, json={'items': []})

    page.route('**/api/readiness/catalog/skus', abort_post)
    page.route('**/api/readiness/catalog/releases', lambda route: route.fulfill(status=200, json={'items': []}))
    page.goto(admin_server['base_url'] + '/admin/readiness')
    catalog = page.locator('#catalog')
    catalog.get_by_placeholder('來源 ID').fill('example')
    catalog.get_by_role('button', name='建立 SKU 草稿').click()
    catalog.get_by_text('確認', exact=True).click()
    catalog.locator('dialog [role=alert]').get_by_text('失敗：', exact=False).wait_for()
    assert catalog.locator('dialog').is_visible()
    assert catalog.get_by_text('確認', exact=True).is_enabled()


def test_catalog_publication_preview_uses_dom(admin_page, admin_server):
    page = admin_page
    page.route(
        '**/api/readiness/catalog/skus/sku-1/publication',
        lambda route: route.fulfill(
            status=200,
            json={
                'label': 'DRAFT',
                'liveMachineControl': False,
                'publication': {'engineeringHash': 'eng-hash'},
                'web3d': {'label': 'STUB', 'manifestId': 'm-1'},
                'assembly': {'label': 'PARTIAL', 'steps': ['步驟一', '步驟二']},
                'ar': {'label': 'MOCK'},
            },
        ),
    )
    page.route('**/api/readiness/catalog/skus', lambda route: route.fulfill(status=200, json={'items': []}))
    page.route('**/api/readiness/catalog/releases', lambda route: route.fulfill(status=200, json={'items': []}))
    page.goto(admin_server['base_url'] + '/admin/readiness#catalog')
    catalog = page.locator('#catalog')
    catalog.get_by_placeholder('出版包 SKU ID').fill('sku-1')
    catalog.get_by_text('查看出版包草稿').click()
    panel = catalog.locator('#rd-catalog-publication')
    panel.get_by_text('Web3D：', exact=False).wait_for()
    assert 'STUB' in panel.inner_text()
    assert '非上架成功' in panel.inner_text()
    assert 'MOCK' in panel.inner_text()
    assert panel.locator('code').filter(has_text='eng-hash').count() == 1


def test_catalog_refresh_lists_skus(admin_page, admin_server):
    page = admin_page
    page.route(
        '**/api/readiness/catalog/skus',
        lambda route: route.fulfill(
            status=200,
            json={'items': [{'skuId': 's-1', 'source': 'kd', 'sourceId': 'p-1', 'engineeringHash': 'h1', 'status': 'DRAFT'}]},
        ),
    )
    page.route(
        '**/api/readiness/catalog/releases',
        lambda route: route.fulfill(
            status=200,
            json={'items': [{'releaseId': 'r-1', 'name': '首批', 'status': 'superseded', 'supersededBy': 'r-2'}]},
        ),
    )
    page.goto(admin_server['base_url'] + '/admin/readiness#catalog')
    catalog = page.locator('#catalog')
    catalog.get_by_text('重新查詢目錄').click()
    catalog.get_by_role('table', name='SKU 草稿').get_by_text('s-1').wait_for()
    assert '已取代' in catalog.locator('[aria-label="發行草稿"]').inner_text()
