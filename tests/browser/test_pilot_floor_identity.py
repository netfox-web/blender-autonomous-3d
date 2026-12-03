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
    expect(panel).to_contain_text('<b>Ada</b>')
    assert panel.locator('b').count() == 0
    assert page.evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth + 2')
