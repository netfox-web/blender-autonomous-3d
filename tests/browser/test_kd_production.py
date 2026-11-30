"""Production planning panel layout and error handling."""
import pytest
from playwright.sync_api import expect

pytestmark = pytest.mark.browser


@pytest.mark.parametrize('width', [400, 1440])
def test_production_panel(admin_page, admin_server, width):
    page = admin_page
    page.set_viewport_size({'width': width, 'height': 900})
    page.goto(admin_server['base_url'] + '/admin/kd', wait_until='domcontentloaded')
    root = page.locator('#kd-production')
    expect(root).to_contain_text('生產規劃')
    root.get_by_role('button', name='建立批次').click()
    expect(root.locator('[aria-live]')).to_contain_text('未完成')
    assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth + 2')


def test_production_results_clear_on_tenant_change(admin_page, admin_server):
    page = admin_page
    page.route('**/api/kd/production-batches', lambda route: route.fulfill(json={'items': [{'batchId': 'batch-a'}]}))
    page.goto(admin_server['base_url'] + '/admin/kd', wait_until='domcontentloaded')
    root = page.locator('#kd-production')
    root.get_by_role('button', name='批次列表與彙總 BOM／五金採購').click()
    expect(root).to_contain_text('batch-a')
    page.locator('#kd-tenant').fill('tenant-b')
    page.locator('#kd-refresh').click()
    expect(root).not_to_contain_text('batch-a')
