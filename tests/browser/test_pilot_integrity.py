"""Integrity status is visible and never rendered as success when blocked."""
import pytest


@pytest.mark.browser
def test_pilot_integrity_blocked(admin_page, admin_server):
    page = admin_page
    page.route('**/api/pilot/health', lambda route: route.fulfill(json={
        'journalIntegrity': {'ok': False, 'status': 'BLOCKED_EVIDENCE'},
        'outboxIntegrity': {'status': 'BLOCKED_EVIDENCE', 'openCount': 2, 'oldestAgeSeconds': 30},
        'isolatedChaosProbe': {'status': 'UNAVAILABLE'},
    }))
    page.goto(admin_server['base_url'] + '/admin/pilot')
    panel = page.locator('#integrity')
    panel.get_by_text('BLOCKED_EVIDENCE', exact=True).first.wait_for()
    assert '滯留筆數' in panel.inner_text()
    assert '2' in panel.inner_text()
    assert '正常' not in panel.inner_text()
    assert panel.locator('.warn').count() == 2
