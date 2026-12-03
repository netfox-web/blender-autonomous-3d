import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.browser


def test_identity_dialog_and_narrow_layout(admin_page, admin_server):
    page = admin_page
    page.set_viewport_size({'width': 400, 'height': 900})
    page.goto(admin_server['base_url'] + '/admin/pilot-floor')
    panel = page.locator('#panel-operator')
    panel.get_by_placeholder('作業員姓名').fill('<b>Ada</b>')
    panel.get_by_role('button', name='註冊作業員').click()
    dialog = panel.locator('dialog')
    expect(dialog).to_be_visible()
    expect(panel.get_by_placeholder('作業員姓名')).to_be_disabled()
    dialog.get_by_role('button', name='確認').click()
    expect(dialog).not_to_be_visible()
    expect(panel.locator('div > p').filter(has_text='<b>Ada</b>')).to_have_count(1)
    assert panel.locator('b').count() == 0
    assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth + 2')


def test_committed_tenant_and_stale_traveler(admin_page, admin_server):
    page = admin_page
    page.goto(admin_server['base_url'] + '/admin/pilot-floor')
    panel = page.locator('#panel-operator')
    tenant = page.locator('#pf-tenant')
    tenant.fill('tenant-a')
    page.locator('#pf-refresh').click()
    expect(panel.get_by_role('status')).not_to_contain_text('載入失敗')
    page.evaluate('''() => {
      const original = window.fetch;
      window.fetch = (url, options) => {
        if (String(url).includes('/traveler')) return new Promise(resolve => {
          window.finishTraveler = () => resolve(new Response(JSON.stringify({valid: true, operations: [{seq: 1, operation: 'STALE STEP', status: 'OPEN'}]}), {status: 200}));
        });
        return original(url, options);
      };
    }''')
    panel.get_by_placeholder('工單編號').fill('test')
    panel.get_by_role('button', name='查詢工單步驟').click()
    tenant.fill('tenant-b')
    tenant.dispatch_event('change')
    panel.get_by_placeholder('作業員姓名').fill('Tenant A Operator')
    with page.expect_request(lambda req: req.method == 'POST' and req.url.endswith('/operators')) as sent:
        panel.get_by_role('button', name='註冊作業員').click()
        expect(panel.locator('dialog')).to_contain_text('tenant-a')
        panel.locator('dialog').get_by_role('button', name='確認').click()
    assert sent.value.headers['x-tenant-id'] == 'tenant-a'
    expect(panel.locator('dialog')).not_to_be_visible()
    expect(panel.locator('div').filter(has_text='Tenant A Operator').first).to_be_visible()
    page.locator('#pf-refresh').click()
    page.evaluate('window.finishTraveler()')
    expect(panel.get_by_role('button', name='查詢工單步驟')).to_be_enabled()
    expect(panel).not_to_contain_text('STALE STEP')
    panel.get_by_placeholder('作業員姓名').fill('Tenant B Operator')
    with page.expect_request(lambda req: req.method == 'POST' and req.url.endswith('/operators')) as sent:
        panel.get_by_role('button', name='註冊作業員').click()
        expect(panel.locator('dialog')).to_contain_text('tenant-b')
        panel.locator('dialog').get_by_role('button', name='確認').click()
    assert sent.value.headers['x-tenant-id'] == 'tenant-b'
    expect(panel.locator('dialog')).not_to_be_visible()
    expect(panel).to_contain_text('Tenant B Operator')
    expect(panel).not_to_contain_text('Tenant A Operator')


def test_create_retries_reuse_idempotency_key(admin_page, admin_server):
    page = admin_page
    page.goto(admin_server['base_url'] + '/admin/pilot-floor')
    panel = page.locator('#panel-operator')
    page.locator('#pf-tenant').fill('identity-retry-test')
    page.locator('#pf-refresh').click()
    attempts = {'operators': [], 'shifts': []}

    def lose_first_response(route):
        request = route.request
        kind = request.url.rsplit('/', 1)[-1]
        if request.method != 'POST' or kind not in attempts:
            route.continue_()
            return
        attempts[kind].append(request.post_data_json['idempotencyKey'])
        if len(attempts[kind]) == 1:
            route.fetch()
            route.abort()
        else:
            route.continue_()

    page.route('**/api/pilot/operator/**', lose_first_response)
    panel.get_by_placeholder('作業員姓名').fill('Retry Operator')
    panel.get_by_role('button', name='註冊作業員').click()
    dialog = panel.locator('dialog')
    dialog.get_by_role('button', name='確認').click()
    expect(panel.get_by_role('status')).to_contain_text('操作失敗')
    expect(dialog).to_be_visible()
    dialog.get_by_role('button', name='確認').click()
    expect(dialog).not_to_be_visible()
    row = panel.locator('div > p').filter(has_text='Retry Operator')
    expect(row).to_have_count(1)
    panel.get_by_placeholder('站點編號').fill('station-1')
    row.get_by_role('button', name='開班').click()
    dialog.get_by_role('button', name='確認').click()
    expect(panel.get_by_role('status')).to_contain_text('操作失敗')
    expect(dialog).to_be_visible()
    dialog.get_by_role('button', name='確認').click()
    expect(dialog).not_to_be_visible()
    expect(panel.locator('p').filter(has_text='station-1 — OPEN')).to_have_count(1)
    assert all(len(keys) == 2 and keys[0] == keys[1] for keys in attempts.values())
    tenant = page.locator('#pf-tenant').input_value().strip()
    for kind in ('operators', 'shifts'):
        response = page.request.get(admin_server['base_url'] + '/api/pilot/operator/' + kind,
                                    headers={'X-Tenant-Id': tenant})
        assert response.ok
        assert len(response.json()['items']) == 1


def test_refresh_failure_preserves_existing_identity_list(admin_page, admin_server):
    page = admin_page
    page.goto(admin_server['base_url'] + '/admin/pilot-floor')
    page.locator('#pf-tenant').fill('identity-refresh-failure')
    page.locator('#pf-refresh').click()
    panel = page.locator('#panel-operator')
    panel.get_by_placeholder('作業員姓名').fill('Preserved Operator')
    panel.get_by_role('button', name='註冊作業員').click()
    dialog = panel.locator('dialog')
    dialog.get_by_role('button', name='確認').click()
    expect(panel.locator('div > p').filter(has_text='Preserved Operator')).to_have_count(1)

    def fail_list(route):
        if route.request.method == 'GET':
            route.abort()
        else:
            route.continue_()

    page.route('**/api/pilot/operator/operators', fail_list)
    page.locator('#pf-refresh').click()
    expect(panel.get_by_role('status')).to_contain_text('載入失敗')
    expect(panel.locator('div > p').filter(has_text='Preserved Operator')).to_have_count(1)
