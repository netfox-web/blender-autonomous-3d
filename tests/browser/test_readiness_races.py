"""Controlled offline readiness requests must never overwrite newer views."""

import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.browser


def test_overview_races_and_truth_labels(admin_page, admin_server):
    page = admin_page
    page.add_init_script("""(() => {
      const realFetch = window.fetch;
      window.readinessRequests = [];
      window.fetch = (url, options) => {
        if (url !== '/api/readiness') return realFetch(url, options);
        return new Promise((resolve, reject) => {
          window.readinessRequests.push({tenant: options.headers['X-Tenant-Id'], resolve, reject});
        });
      };
      window.respondReadiness = (index, body) => window.readinessRequests[index].resolve(
        new Response(JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}}));
    })();""")
    page.goto(admin_server['base_url'] + '/admin/readiness')
    page.wait_for_function('() => window.readinessRequests && window.readinessRequests.length === 1')
    page.locator('#rd-tenant').evaluate("el => { el.value = 'tenant-b'; el.dispatchEvent(new Event('change')); }")
    page.wait_for_function('() => window.readinessRequests && window.readinessRequests.length === 2')
    assert page.evaluate('window.readinessRequests.map(r => r.tenant)')[-1] == 'tenant-b'
    page.evaluate("""() => window.respondReadiness(1, {
      labels: {mockFlag: 'MOCK', configFlag: 'CONFIG_ESTIMATE'},
      mockFlag: true, configFlag: true, item: {label: 'PARTIAL', ready: true}
    })""")
    for key, label in [('mockFlag', 'MOCK'), ('configFlag', 'CONFIG_ESTIMATE'), ('item', 'PARTIAL')]:
        row = page.locator('#rd-overview-table tr', has_text=key)
        expect(row).to_contain_text(label)
        expect(row).to_contain_text('ready=true（非實機／量產就緒）')
    page.evaluate("""async () => {
      window.respondReadiness(0, {oldTenant: true});
      await new Promise(resolve => setTimeout(resolve, 0));
    }""")
    assert 'oldTenant' not in page.locator('#rd-overview-table').inner_text()
    page.locator('#rd-reload-overview').click()
    page.locator('#rd-reload-overview').click()
    page.wait_for_function('() => window.readinessRequests && window.readinessRequests.length === 4')
    page.evaluate("window.respondReadiness(3, {newest: true})")
    expect(page.locator('#rd-overview-table')).to_contain_text('newest')
    page.evaluate("""async () => {
      window.readinessRequests[2].reject(new Error('old error'));
      await new Promise(resolve => setTimeout(resolve, 0));
    }""")
    expect(page.locator('#rd-overview-table')).to_contain_text('newest')
    assert '載入失敗' not in page.locator('#rd-overview-status').inner_text()


def test_kpi_values_are_not_boolean_readiness(admin_page, admin_server):
    page = admin_page
    page.route('**/api/kpi', lambda route: route.fulfill(json={
        'availableRemnants': 0, 'remnantReuseCount': 5, 'trueScrap': None,
        'labels': {'MOCK': ['mockMetric']},
    }))
    page.goto(admin_server['base_url'] + '/admin/readiness')
    table = page.locator('#rd-kpi-table')
    expect(table).to_contain_text('remnantReuseCount')
    row = table.locator('tr', has_text='remnantReuseCount')
    assert '5' in row.inner_text()
    assert '未就緒' not in row.inner_text()
    assert '—' in table.locator('tr', has_text='trueScrap').inner_text()
    expect(table).to_contain_text('MOCK')
