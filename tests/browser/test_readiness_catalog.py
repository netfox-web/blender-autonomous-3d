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
                'assembly': {
                    'label': 'PARTIAL',
                    'steps': {'version': 2, 'steps': [{'title': '步驟一'}, {'title': '步驟二'}], 'manifestHash': 'mh-test'},
                },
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
    assert '步驟一' in panel.inner_text()
    assert '尚無組裝步驟明細' not in panel.inner_text()


def test_catalog_tenant_switch_ignores_stale_lists(admin_page, admin_server):
    page = admin_page
    pending_a = {'resolve': None}

    def skus_handler(route):
        tid = route.request.headers.get('x-tenant-id', '')
        if tid == 'tenant-a':
            def finish():
                route.fulfill(
                    status=200,
                    json={'items': [{'skuId': 'stale-a', 'source': 'kd', 'sourceId': 'p-a', 'engineeringHash': 'h-a', 'status': 'DRAFT'}]},
                )
            pending_a['resolve'] = finish
            return
        route.fulfill(status=200, json={'items': []})

    page.route('**/api/readiness/catalog/skus', skus_handler)
    page.route('**/api/readiness/catalog/releases', lambda route: route.fulfill(status=200, json={'items': []}))
    page.goto(admin_server['base_url'] + '/admin/readiness#catalog')
    catalog = page.locator('#catalog')
    catalog.get_by_text('重新查詢目錄').click()
    page.locator('#rd-tenant').fill('tenant-b')
    page.locator('#rd-tenant').dispatch_event('change')
    assert 'stale-a' not in (catalog.inner_text() or '')
    assert catalog.get_by_role('table', name='SKU 草稿').is_hidden()
    if pending_a['resolve']:
        pending_a['resolve']()
    assert 'stale-a' not in (catalog.inner_text() or '')


def test_catalog_tenant_switch_clears_publication(admin_page, admin_server):
    page = admin_page
    pending_a = {'resolve': None}

    def publication_handler(route):
        tid = route.request.headers.get('x-tenant-id', '')
        if tid == 'tenant-a':

            def finish():
                route.fulfill(
                    status=200,
                    json={
                        'label': 'DRAFT',
                        'liveMachineControl': False,
                        'publication': {'engineeringHash': 'stale-hash'},
                        'web3d': {'label': 'STUB'},
                        'assembly': {'label': 'PARTIAL', 'steps': {'steps': [{'title': '舊租戶步驟'}]}},
                    },
                )

            pending_a['resolve'] = finish
            return
        route.fulfill(status=200, json={'label': 'DRAFT', 'liveMachineControl': False, 'publication': {}, 'web3d': {'label': 'STUB'}})

    page.route('**/api/readiness/catalog/skus/*/publication', publication_handler)
    page.route('**/api/readiness/catalog/skus', lambda route: route.fulfill(status=200, json={'items': []}))
    page.route('**/api/readiness/catalog/releases', lambda route: route.fulfill(status=200, json={'items': []}))
    page.goto(admin_server['base_url'] + '/admin/readiness#catalog')
    catalog = page.locator('#catalog')
    catalog.get_by_placeholder('出版包 SKU ID').fill('sku-stale')
    catalog.get_by_text('查看出版包草稿').click()
    page.locator('#rd-tenant').fill('tenant-b')
    page.locator('#rd-tenant').dispatch_event('change')
    panel = catalog.locator('#rd-catalog-publication')
    assert panel.is_hidden()
    if pending_a['resolve']:
        pending_a['resolve']()
    assert '舊租戶步驟' not in (catalog.inner_text() or '')
    assert 'stale-hash' not in (catalog.inner_text() or '')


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
