"""Catalog confirmation pins tenant and inputs and fits a narrow viewport."""
import pytest

from fox3d.kd import assembly_instruction_v2

pytestmark = pytest.mark.browser


def track_stale_response(page):
    page.add_init_script("""(() => {
        const original = window.fetch;
        window.fetch = (...args) => original(...args).then(response => {
            const originalJson = response.json.bind(response);
            response.json = () => originalJson().then(data => {
                if (data.items?.[0]?.skuId === 'stale-a' || data.publication?.engineeringHash === 'stale-hash') {
                    setTimeout(() => { window.staleResponseProcessed = true; }, 0);
                }
                return data;
            });
            return response;
        });
    })()""")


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
    manifest = assembly_instruction_v2(
        {'steps': [{'step': 1, 'parts': ['panel', '<img src=x>'],
                    'hardware': ['cam'], 'tool': 'hex_key', 'warning': 'Careful'}]},
        {'productId': 'product-1'}, {},
    )
    manifest['steps'].extend([{'title': '步驟二'}, None, {}])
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
                    'steps': manifest,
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
    rows = panel.locator('li').all_text_contents()
    assert rows == ['步驟 1 · 零件：panel、<img src=x> · 連接件：cam · 工具：hex_key · 警告：Careful',
                    '步驟二', '步驟資料不完整', '步驟資料不完整']
    assert panel.locator('img').count() == 0
    assert '[object Object]' not in panel.inner_text()
    assert '尚無組裝步驟明細' not in panel.inner_text()


def test_catalog_tenant_switch_ignores_stale_lists(admin_page, admin_server):
    page = admin_page
    track_stale_response(page)
    pending = []
    counts = {'tenant-a': 0}

    def skus_handler(route):
        tid = route.request.headers.get('x-tenant-id', '')
        if tid == 'tenant-a':
            counts[tid] += 1
            if counts[tid] == 2:
                pending.append(route)
                return
        item = {'skuId': 'sku-' + tid, 'source': 'kd', 'sourceId': 'p', 'engineeringHash': 'h', 'status': 'DRAFT'}
        route.fulfill(status=200, json={'items': [item]})

    page.route('**/api/readiness/catalog/skus', skus_handler)
    page.route('**/api/readiness/catalog/releases', lambda route: route.fulfill(status=200, json={'items': []}))
    page.goto(admin_server['base_url'] + '/admin/readiness#catalog')
    catalog = page.locator('#catalog')
    tenant = page.locator('#rd-tenant')
    tenant.fill('tenant-a')
    tenant.dispatch_event('change')
    catalog.get_by_text('重新查詢目錄').click()
    catalog.get_by_role('table', name='SKU 草稿').get_by_text('sku-tenant-a').wait_for()
    catalog.get_by_text('重新查詢目錄').click()
    assert len(pending) == 1
    tenant.fill('tenant-b')
    tenant.dispatch_event('change')
    assert catalog.get_by_role('table', name='SKU 草稿').is_hidden()
    catalog.get_by_text('重新查詢目錄').click()
    catalog.get_by_role('table', name='SKU 草稿').get_by_text('sku-tenant-b').wait_for()
    pending[0].fulfill(status=200, json={'items': [{'skuId': 'stale-a', 'source': 'kd', 'sourceId': 'p', 'engineeringHash': 'h', 'status': 'DRAFT'}]})
    page.wait_for_function('() => window.staleResponseProcessed === true')
    assert 'stale-a' not in catalog.inner_text()
    assert 'sku-tenant-a' not in catalog.inner_text()
    assert 'sku-tenant-b' in catalog.inner_text()


def test_catalog_tenant_switch_clears_publication(admin_page, admin_server):
    page = admin_page
    track_stale_response(page)
    pending = []
    counts = {'tenant-a': 0}

    def publication_handler(route):
        tid = route.request.headers.get('x-tenant-id', '')
        if tid == 'tenant-a':
            counts[tid] += 1
            if counts[tid] == 2:
                pending.append(route)
                return
        route.fulfill(status=200, json={'label': 'DRAFT', 'liveMachineControl': False,
                                      'publication': {'engineeringHash': 'hash-' + tid}, 'web3d': {'label': 'STUB'}})

    page.route('**/api/readiness/catalog/skus/*/publication', publication_handler)
    page.route('**/api/readiness/catalog/skus', lambda route: route.fulfill(status=200, json={'items': []}))
    page.route('**/api/readiness/catalog/releases', lambda route: route.fulfill(status=200, json={'items': []}))
    page.goto(admin_server['base_url'] + '/admin/readiness#catalog')
    catalog = page.locator('#catalog')
    tenant = page.locator('#rd-tenant')
    tenant.fill('tenant-a')
    tenant.dispatch_event('change')
    catalog.get_by_placeholder('出版包 SKU ID').fill('sku-1')
    button = catalog.get_by_text('查看出版包草稿')
    panel = catalog.locator('#rd-catalog-publication')
    button.click()
    panel.get_by_text('hash-tenant-a').wait_for()
    button.click()
    assert len(pending) == 1
    tenant.fill('tenant-b')
    tenant.dispatch_event('change')
    assert panel.is_hidden()
    catalog.get_by_placeholder('出版包 SKU ID').fill('sku-2')
    button.click()
    panel.get_by_text('hash-tenant-b').wait_for()
    pending[0].fulfill(status=200, json={'label': 'DRAFT', 'liveMachineControl': False,
                                         'publication': {'engineeringHash': 'stale-hash'}, 'web3d': {'label': 'STUB'}})
    page.wait_for_function('() => window.staleResponseProcessed === true')
    assert 'stale-hash' not in panel.inner_text()
    assert 'hash-tenant-a' not in panel.inner_text()
    assert 'hash-tenant-b' in panel.inner_text()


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
