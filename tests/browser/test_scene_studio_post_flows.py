from __future__ import annotations

import json
from typing import Any

import pytest
from playwright.sync_api import Page, Route

pytestmark = pytest.mark.browser

_WAIT_TOKEN = 0


def _wait_for_pending(page: Page, getter_name: str, expected: int) -> None:
    global _WAIT_TOKEN
    _WAIT_TOKEN += 1
    page.wait_for_function(
        """([name, target, token]) => {
            const store = (window.__fox3dPendingWait = window.__fox3dPendingWait || {});
            const entry = (store[name] = store[name] || { token: 0, value: -1, busy: false });
            if (entry.token !== token) {
                entry.token = token;
                entry.value = -1;
                entry.busy = false;
            }
            if (!entry.busy && typeof window[name] === 'function') {
                entry.busy = true;
                window[name]().then(
                    n => {
                        if (entry.token === token) {
                            entry.value = Number(n);
                            entry.busy = false;
                        }
                    },
                    () => {
                        if (entry.token === token) {
                            entry.busy = false;
                        }
                    }
                );
            }
            return entry.value >= target;
        }""",
        arg=[getter_name, expected, _WAIT_TOKEN],
    )


def open_studio(page: Page, server: dict[str, Any]) -> None:
    page.goto(server['base_url'] + '/admin/recipes/scenes', wait_until='domcontentloaded')
    page.wait_for_function("() => document.querySelectorAll('#matrix-scenes-list input').length > 0")
    page.locator('[data-tab="tab-matrix"]').click()


def test_wait_for_pending_repolls_until_target_reached(admin_page: Page) -> None:
    page = admin_page
    gate_polls = 0
    current_target = 1

    def pending_count() -> int:
        nonlocal gate_polls
        gate_polls += 1
        if gate_polls in (1, 3):
            return current_target - 1
        return current_target

    page.expose_function('__fox3dPendingSelfTest', pending_count)
    _wait_for_pending(page, '__fox3dPendingSelfTest', 1)
    assert gate_polls >= 2
    current_target = 2
    _wait_for_pending(page, '__fox3dPendingSelfTest', 2)
    assert gate_polls >= 4


def test_batch_inflight_and_network_error(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    pending: list[Route] = []

    def hold_post(route: Route) -> None:
        if route.request.method == 'POST':
            pending.append(route)
            return
        route.continue_()

    page.expose_function('__fox3dPendingBatches', lambda: len(pending))
    page.route('**/api/ecommerce-scenes/batches', hold_post)
    open_studio(page, admin_server)
    page.locator('#blender-matrix-btn').click()
    page.wait_for_function("() => document.querySelector('#blender-matrix-btn').disabled")
    _wait_for_pending(page, '__fox3dPendingBatches', 1)
    assert len(pending) == 1
    page.locator('#blender-matrix-btn').evaluate("el => el.dispatchEvent(new MouseEvent('click', {bubbles:true}))")
    assert len(pending) == 1
    first_key = json.loads(pending[0].request.post_data or '{}')['idempotencyKey']
    pending[0].abort()
    # The automatic network retry keeps the button disabled and carries the same key.
    _wait_for_pending(page, '__fox3dPendingBatches', 2)
    assert page.locator('#blender-matrix-btn').is_disabled()
    assert len(pending) == 2
    assert json.loads(pending[1].request.post_data or '{}')['idempotencyKey'] == first_key
    pending[1].abort()
    page.wait_for_function("() => !document.querySelector('#blender-matrix-btn').disabled")
    assert page.locator('#studio-notice').evaluate("el => el.classList.contains('error')")


def test_cancelled_batch_is_not_reported_as_success(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    batch = {'batchId': 'batch1', 'state': 'cancelled', 'completed': 1, 'total': 1,
             'succeeded': 0, 'failed': 0, 'items': [{'itemId': 'item_01', 'state': 'cancelled',
             'sceneName': 'Scene', 'themeLabel': 'Theme', 'viewLabel': 'View', 'index': 1}]}
    seen: list[str] = []

    def handle(route: Route) -> None:
        seen.append(route.request.method)
        route.fulfill(json=batch)

    page.route('**/api/ecommerce-scenes/batches', handle)
    page.route('**/api/ecommerce-scenes/batches/batch1', handle)
    open_studio(page, admin_server)
    page.locator('#blender-matrix-btn').click()
    page.wait_for_function("() => document.querySelector('#blender-batch-status').textContent.includes('已取消')")
    assert '已完成' not in page.locator('#blender-batch-status').inner_text()
    assert page.locator('#blender-batch-status').evaluate("el => el.classList.contains('bad')")
    assert seen.count('POST') == 1


def test_cancel_button_posts_snapshot_and_shows_cancelled(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    running = {'batchId': 'batch2', 'state': 'running', 'completed': 0, 'total': 1,
               'succeeded': 0, 'failed': 0, 'items': []}
    cancelled = {**running, 'state': 'cancelled', 'completed': 1, 'cancelled': 1}
    calls: list[str] = []
    pending_gets: list[Route] = []

    def cancel(route: Route) -> None:
        calls.append(route.request.url)
        route.fulfill(json=cancelled)

    page.route('**/api/ecommerce-scenes/batches', lambda route: route.fulfill(json=running))
    page.expose_function('__fox3dPendingCancelPoll', lambda: len(pending_gets))
    page.route('**/api/ecommerce-scenes/batches/batch2', lambda route: pending_gets.append(route))
    page.route('**/api/ecommerce-scenes/batches/batch2/cancel', cancel)
    page.on('dialog', lambda dialog: dialog.accept())
    open_studio(page, admin_server)
    page.locator('#blender-matrix-btn').click()
    _wait_for_pending(page, '__fox3dPendingCancelPoll', 1)
    page.locator('#batch-cancel').click()
    page.wait_for_function("() => document.querySelector('#blender-batch-status').textContent.includes('已取消')")
    assert len(calls) == 1
    assert len(pending_gets) == 1
    assert '已完成' not in page.locator('#blender-batch-status').inner_text()
    pending_gets[0].abort()


def _history_batch(idx: int, *, state: str = 'completed', succeeded: int = 1, failed: int = 0) -> dict[str, Any]:
    bid = f'hist_{idx:02d}'
    return {
        'batchId': bid,
        'cabinetName': f'櫃體 {bid}',
        'cabinetSku': f'SKU-{bid}',
        'createdAt': f'2026-11-18T10:{idx:02d}:00Z',
        'state': state,
        'total': 1,
        'completed': 1,
        'succeeded': succeeded,
        'failed': failed,
        'items': [],
    }


def test_batch_history_load_more_and_state_filter_single_inflight(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    page1 = [
        _history_batch(1, state='completed', succeeded=1, failed=0),
        _history_batch(2, state='failed', succeeded=0, failed=1),
        _history_batch(3, state='cancelled', succeeded=0, failed=0),
        *[_history_batch(i) for i in range(4, 16)],
    ]
    page2 = [_history_batch(i) for i in range(16, 19)]
    pending_more: list[Route] = []
    history_queries: list[str] = []

    def handle_history(route: Route) -> None:
        url = route.request.url
        if route.request.method != 'GET' or '/api/ecommerce-scenes/batches?' not in url:
            route.fallback()
            return
        q = url.split('?', 1)[1]
        history_queries.append(q)
        if 'state=failed' in q:
            route.fulfill(json={'items': [page1[1]], 'total': 1, 'offset': 0, 'limit': 15, 'skipped': 0})
            return
        if 'offset=15' in q:
            pending_more.append(route)
            return
        route.fulfill(json={'items': page1, 'total': 18, 'offset': 0, 'limit': 15, 'skipped': 1})

    page.expose_function('__fox3dPendingMore', lambda: len(pending_more))
    page.route('**/api/ecommerce-scenes/batches?**', handle_history)
    page.route('**/api/ecommerce-scenes/batches/hist_02', lambda route: route.fulfill(json=page1[1]))
    page.route('**/api/ecommerce-scenes/batches/hist_01', lambda route: route.fulfill(json=page1[0]))
    open_studio(page, admin_server)
    page.wait_for_function("() => document.querySelectorAll('#batch-history-list .batch-history-row').length === 15")

    failed_row = page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_02"]')
    cancelled_row = page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_03"]')
    assert '失敗' in failed_row.locator('.batch-history-status').inner_text()
    assert '完成' not in failed_row.locator('.batch-history-status').inner_text()
    assert '已取消' in cancelled_row.locator('.batch-history-status').inner_text()
    assert '完成' not in cancelled_row.locator('.batch-history-status').inner_text()

    failed_row.locator('.history-open-btn').click()
    page.wait_for_function("() => document.querySelector('#blender-batch-status').textContent.includes('失敗')")
    assert '已完成' not in page.locator('#blender-batch-status').inner_text()
    assert page.locator('#blender-batch-status').evaluate("el => el.classList.contains('bad')")

    zip_href = page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_01"] .history-zip-link').get_attribute('href')
    assert zip_href == '/api/ecommerce-scenes/batches/hist_01/zip?workspace=sonaqueen-home'

    more_btn = page.locator('#batch-history-more')
    assert not more_btn.is_hidden()
    more_btn.click()
    page.wait_for_function("() => document.querySelector('#batch-history-more').disabled")
    _wait_for_pending(page, '__fox3dPendingMore', 1)
    assert len(pending_more) == 1
    more_btn.evaluate("el => el.dispatchEvent(new MouseEvent('click', {bubbles:true}))")
    assert len(pending_more) == 1

    pending_more[0].fulfill(json={'items': page2, 'total': 18, 'offset': 15, 'limit': 15, 'skipped': 1})
    page.wait_for_function("() => document.querySelectorAll('#batch-history-list .batch-history-row').length === 18")
    assert more_btn.is_hidden()

    page.select_option('#batch-history-state', 'failed')
    page.wait_for_function("() => document.querySelectorAll('#batch-history-list .batch-history-row').length === 1")
    assert any('state=failed' in q for q in history_queries)



@pytest.mark.parametrize('filter_state', ['running', 'completed'])
def test_poll_completion_refreshes_filtered_history(
    admin_page: Page, admin_server: dict[str, Any], filter_state: str
) -> None:
    page = admin_page
    running = _history_batch(1, state='running', succeeded=0)
    completed = _history_batch(1)
    pending_poll: list[Route] = []
    finished = False
    detail_calls = 0
    history_queries: list[str] = []

    def history(route: Route) -> None:
        query = route.request.url.split('?', 1)[1]
        history_queries.append(query)
        current = completed if finished else running
        matches = f'state={current["state"]}' in query or 'state=' not in query
        route.fulfill(json={'items': [current] if matches else [], 'total': int(matches),
                            'offset': 0, 'limit': 15, 'skipped': 0})

    def detail(route: Route) -> None:
        nonlocal detail_calls
        detail_calls += 1
        if detail_calls == 1:
            route.fulfill(json=running)
        else:
            pending_poll.append(route)

    page.expose_function('__fox3dPendingPoll', lambda: len(pending_poll))
    page.expose_function(
        '__fox3dFilteredHistoryQueries',
        lambda: sum(f'state={filter_state}' in q and 'offset=0' in q for q in history_queries),
    )
    page.route('**/api/ecommerce-scenes/batches?**', history)
    page.route('**/api/ecommerce-scenes/batches/hist_01', detail)
    open_studio(page, admin_server)
    page.locator('#batch-history-list .history-open-btn').wait_for()
    page.select_option('#batch-history-state', filter_state)
    expected_initial = 1 if filter_state == 'running' else 0
    _wait_for_pending(page, '__fox3dFilteredHistoryQueries', 1)
    page.wait_for_function(
        "n => document.querySelectorAll('#batch-history-list .batch-history-row').length === n",
        arg=expected_initial,
    )
    page.wait_for_function("() => !document.querySelector('#batch-history-refresh').disabled")
    _wait_for_pending(page, '__fox3dPendingPoll', 1)
    assert len(pending_poll) == 1
    finished = True
    pending_poll[0].fulfill(json=completed)
    expected_final = 0 if filter_state == 'running' else 1
    page.wait_for_function(
        "n => document.querySelectorAll('#batch-history-list .batch-history-row').length === n "
        "&& document.querySelector('#batch-history-summary').textContent.includes(`共 ${n} 批`)",
        arg=expected_final,
    )
    assert page.locator('#batch-history-more').is_hidden()
    assert sum(f'state={filter_state}' in q and 'offset=0' in q for q in history_queries) >= 2
    if expected_final:
        assert page.locator('#batch-history-list .batch-history-row').get_attribute('data-state') == 'completed'

def test_batch_history_delete_confirm_snapshot_and_single_inflight(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    b1 = _history_batch(1, state='completed', succeeded=1)
    b2 = _history_batch(2, state='completed', succeeded=1)
    pending_deletes: list[Route] = []

    page.expose_function('__fox3dPendingDeletes', lambda: len(pending_deletes))
    page.route(
        '**/api/ecommerce-scenes/batches?**',
        lambda route: route.fulfill(json={'items': [b1, b2], 'total': 2, 'offset': 0, 'limit': 15, 'skipped': 0}),
    )
    page.route('**/api/ecommerce-scenes/batches/hist_01', lambda route: (
        pending_deletes.append(route) if route.request.method == 'DELETE' else route.fulfill(json=b1)
    ))
    page.route('**/api/ecommerce-scenes/batches/hist_02', lambda route: (
        pending_deletes.append(route) if route.request.method == 'DELETE' else route.fulfill(json=b2)
    ))

    open_studio(page, admin_server)
    page.wait_for_function("() => document.querySelectorAll('#batch-history-list .batch-history-row').length === 2")

    page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_01"] .history-delete-btn').click()
    assert page.evaluate("() => document.getElementById('batch-delete-dialog').open") is True
    assert page.evaluate("() => document.getElementById('batch-delete-dialog').returnValue") == ''
    assert page.evaluate("() => document.getElementById('batch-history-list').inert") is True

    # Attempt a late click on the second row's delete button while the modal is open; snapshot must stay on hist_01.
    page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_02"] .history-delete-btn').evaluate(
        "el => el.dispatchEvent(new MouseEvent('click', {bubbles:true}))"
    )

    confirm_btn = page.locator('#batch-delete-confirm')
    confirm_btn.click()
    page.wait_for_function("() => document.getElementById('batch-delete-confirm').disabled")
    _wait_for_pending(page, '__fox3dPendingDeletes', 1)
    assert len(pending_deletes) == 1
    assert pending_deletes[0].request.url.endswith('/api/ecommerce-scenes/batches/hist_01')

    # Second click while DELETE is in flight must not send another request.
    confirm_btn.evaluate("el => el.dispatchEvent(new MouseEvent('click', {bubbles:true}))")
    assert len(pending_deletes) == 1

    pending_deletes[0].fulfill(json={'deleted': 'hist_01'})
    page.wait_for_function("() => document.querySelectorAll('#batch-history-list .batch-history-row').length === 1")
    assert page.evaluate("() => document.getElementById('batch-delete-dialog').open") is False
    assert page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_02"]').count() == 1

    # Opening the dialog again resets returnValue to empty before showModal.
    page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_02"] .history-delete-btn').click()
    assert page.evaluate("() => document.getElementById('batch-delete-dialog').returnValue") == ''
    page.locator('#batch-delete-cancel').click()
    assert len(pending_deletes) == 1

    # Network error on DELETE keeps the row, shows error notice, and re-enables confirm button.
    page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_02"] .history-delete-btn').click()
    confirm_btn.click()
    page.wait_for_function("() => document.getElementById('batch-delete-confirm').disabled")
    _wait_for_pending(page, '__fox3dPendingDeletes', 2)
    assert len(pending_deletes) == 2
    pending_deletes[1].abort()
    page.wait_for_function("() => !document.getElementById('batch-delete-confirm').disabled")
    assert page.locator('#studio-notice').evaluate("el => el.classList.contains('error')")
    assert page.locator('#batch-history-list .batch-history-row[data-batch-id="hist_02"]').count() == 1


def test_stale_batch_response_cannot_overwrite_selection(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    first = _history_batch(1)
    second = _history_batch(2, state='failed', succeeded=0, failed=1)
    pending: list[Route] = []
    page.add_init_script("""(() => {
        const original = window.fetch;
        window.fetch = async (...args) => {
            const response = await original(...args);
            if (String(args[0]).endsWith('/batches/hist_01')) {
                const json = response.json.bind(response);
                response.json = async () => {
                    const result = await json();
                    window.__staleBatchRead = true;
                    return result;
                };
            }
            return response;
        };
    })()""")
    page.expose_function('__fox3dStaleBatch', lambda: len(pending))
    page.route('**/api/ecommerce-scenes/batches?**', lambda route: route.fulfill(
        json={'items': [first, second], 'total': 2, 'offset': 0, 'limit': 15, 'skipped': 0}
    ))
    page.route('**/api/ecommerce-scenes/batches/hist_01', lambda route: pending.append(route))
    page.route('**/api/ecommerce-scenes/batches/hist_02', lambda route: route.fulfill(json=second))
    open_studio(page, admin_server)
    page.locator('[data-batch-id="hist_01"] .history-open-btn').click()
    _wait_for_pending(page, '__fox3dStaleBatch', 1)
    page.locator('[data-batch-id="hist_02"] .history-open-btn').click()
    page.wait_for_function("() => document.querySelector('#blender-batch-status').textContent.includes('失敗')")
    pending[0].fulfill(json=first)
    page.wait_for_function("() => window.__staleBatchRead === true")
    assert page.locator('#batch-picker').input_value() == 'hist_02'
    assert '失敗' in page.locator('#blender-batch-status').inner_text()


def test_ai_failure_and_hostile_batch_text_are_not_success_or_markup(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    hostile = '<img src=x onerror="window.injected=1">'
    batch = {**_history_batch(1), 'cabinetName': hostile, 'items': [{
        'itemId': 'item1', 'index': 1, 'state': 'succeeded', 'aiState': 'failed',
        'aiError': hostile, 'sceneName': hostile, 'themeLabel': hostile, 'viewLabel': hostile,
        'aiVariants': [{'state': 'failed', 'error': hostile}],
    }]}
    page.route('**/api/ecommerce-scenes/batches?**', lambda route: route.fulfill(
        json={'items': [batch], 'total': 1, 'offset': 0, 'limit': 15, 'skipped': 0}
    ))
    page.route('**/api/ecommerce-scenes/batches/hist_01', lambda route: route.fulfill(json=batch))
    open_studio(page, admin_server)
    page.locator('[data-batch-id="hist_01"] .history-open-btn').click()
    page.wait_for_function("() => document.querySelector('#blender-gallery').textContent.includes('AI 實景失敗')")
    assert hostile in page.locator('#blender-gallery').inner_text()
    assert '失敗' in page.locator('#blender-batch-status').inner_text()
    assert page.locator('#blender-gallery img[src="x"]').count() == 0
    assert page.evaluate('window.injected || 0') == 0


def test_scene_save_disables_button_and_recovers_from_network_error(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    pending: list[Route] = []
    page.expose_function('__fox3dPendingSceneSave', lambda: len(pending))
    page.route('**/api/ecommerce-scenes/scenes', lambda route: pending.append(route))
    page.goto(admin_server['base_url'] + '/admin/recipes/scenes', wait_until='domcontentloaded')
    page.wait_for_function("() => document.querySelectorAll('#matrix-scenes-list input').length > 0")
    page.locator('[data-tab="tab-scene"]').click()
    button = page.locator('#save-scene-btn')
    button.click()
    _wait_for_pending(page, '__fox3dPendingSceneSave', 1)
    assert button.is_disabled()
    button.evaluate("el => el.dispatchEvent(new MouseEvent('click', {bubbles:true}))")
    assert len(pending) == 1
    pending[0].abort()
    page.wait_for_function("() => !document.querySelector('#save-scene-btn').disabled")
    assert page.locator('#studio-notice').evaluate("el => el.classList.contains('error')")


def test_late_ai_layout_does_not_replace_selected_scene(admin_page: Page, admin_server: dict[str, Any]) -> None:
    page = admin_page
    pending: list[Route] = []
    page.expose_function('__fox3dPendingLayout', lambda: len(pending))
    page.add_init_script("""(() => {
        const original = window.fetch;
        window.fetch = async (...args) => {
            const response = await original(...args);
            if (String(args[0]).endsWith('/ai-layout')) {
                const json = response.json.bind(response);
                response.json = async () => {
                    const result = await json(); window.__layoutRead = true; return result;
                };
            }
            return response;
        };
    })()""")
    page.route('**/api/ecommerce-scenes/ai-layout', lambda route: pending.append(route))
    page.goto(admin_server['base_url'] + '/admin/recipes/scenes', wait_until='domcontentloaded')
    page.wait_for_function("() => document.querySelectorAll('#scene-tabs [data-scene-id]').length > 1")
    page.locator('[data-tab="tab-scene"]').click()
    page.locator('#ai-prompt').fill('測試室內設計')
    page.locator('#ai-layout-btn').click()
    _wait_for_pending(page, '__fox3dPendingLayout', 1)
    page.locator('#scene-tabs [data-scene-id]').nth(1).click()
    selected = page.locator('#scene-name').input_value()
    pending[0].fulfill(json={'id': 'late', 'name': '過期設計', 'props': []})
    page.wait_for_function('() => window.__layoutRead === true')
    assert page.locator('#scene-name').input_value() == selected


def _running_batch_for_poll(batch_id: str = 'batch_poll') -> dict[str, Any]:
    return {
        'batchId': batch_id,
        'state': 'running',
        'completed': 0,
        'total': 1,
        'succeeded': 0,
        'failed': 0,
        'items': [{
            'itemId': 'item_01',
            'state': 'running',
            'sceneName': 'Scene',
            'themeLabel': 'Theme',
            'viewLabel': 'View',
            'index': 1,
        }],
    }


def test_running_batch_poll_survives_scene_switch(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    batch_id = 'batch_scene_switch'
    running = _running_batch_for_poll(batch_id)
    completed = {**running, 'state': 'completed', 'completed': 1, 'succeeded': 1,
                 'items': [{**running['items'][0], 'state': 'succeeded'}]}
    detail_calls = 0
    pending_poll: list[Route] = []

    def batches(route: Route) -> None:
        if route.request.method == 'POST':
            route.fulfill(json=running)
            return
        route.fallback()

    def detail(route: Route) -> None:
        nonlocal detail_calls
        detail_calls += 1
        if detail_calls == 1:
            route.fulfill(json=running)
            return
        pending_poll.append(route)

    page.expose_function('__fox3dPendingPoll', lambda: len(pending_poll))
    page.route('**/api/ecommerce-scenes/batches', batches)
    page.route(f'**/api/ecommerce-scenes/batches/{batch_id}', detail)
    open_studio(page, admin_server)
    page.locator('#blender-matrix-btn').click()
    _wait_for_pending(page, '__fox3dPendingPoll', 1)
    page.locator('[data-tab="tab-scene"]').click()
    page.locator('#scene-tabs [data-scene-id]').nth(1).click()
    pending_poll[0].fulfill(json=completed)
    page.wait_for_function(
        "() => document.querySelector('#blender-batch-status').textContent.includes('已完成')"
    )
    assert '執行中' not in page.locator('#blender-batch-status').inner_text()


def test_running_batch_poll_survives_new_scene(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    batch_id = 'batch_new_scene'
    running = _running_batch_for_poll(batch_id)
    completed = {**running, 'state': 'completed', 'completed': 1, 'succeeded': 1,
                 'items': [{**running['items'][0], 'state': 'succeeded'}]}
    detail_calls = 0
    pending_poll: list[Route] = []

    def batches(route: Route) -> None:
        if route.request.method == 'POST':
            route.fulfill(json=running)
            return
        route.fallback()

    def detail(route: Route) -> None:
        nonlocal detail_calls
        detail_calls += 1
        if detail_calls == 1:
            route.fulfill(json=running)
            return
        pending_poll.append(route)

    page.expose_function('__fox3dPendingPoll', lambda: len(pending_poll))
    page.route('**/api/ecommerce-scenes/batches', batches)
    page.route(f'**/api/ecommerce-scenes/batches/{batch_id}', detail)
    open_studio(page, admin_server)
    page.locator('#blender-matrix-btn').click()
    _wait_for_pending(page, '__fox3dPendingPoll', 1)
    page.locator('[data-tab="tab-scene"]').click()
    page.locator('#new-scene-btn').click()
    pending_poll[0].fulfill(json=completed)
    page.wait_for_function(
        "() => document.querySelector('#blender-batch-status').textContent.includes('已完成')"
    )
    assert page.locator('#download-zip-link').evaluate('el => !el.hidden')


def test_batch_submission_response_after_scene_switch_does_not_take_over(
    admin_page: Page, admin_server: dict[str, Any]
) -> None:
    page = admin_page
    pending: list[Route] = []
    page.expose_function('__fox3dPendingSubmitScene', lambda: len(pending))
    page.route('**/api/ecommerce-scenes/batches', lambda route: pending.append(route))
    open_studio(page, admin_server)
    page.locator('#blender-matrix-btn').click()
    _wait_for_pending(page, '__fox3dPendingSubmitScene', 1)
    page.locator('[data-tab="tab-scene"]').click()
    page.locator('#scene-tabs [data-scene-id]').nth(1).click()
    pending[0].fulfill(json=_history_batch(1))
    page.wait_for_function("() => !document.querySelector('#blender-matrix-btn').disabled")
    assert '已完成' not in page.locator('#blender-batch-status').inner_text()


@pytest.mark.parametrize('field,value', [
    ('aiState', 'BLOCKED_SAFETY'), ('aiState', 'MOCK'),
    ('fleetStatus', 'BLOCKED_CAPACITY'), ('state', 'MOCK'),
])
def test_terminal_failure_states_are_not_success(admin_page: Page, admin_server: dict[str, Any], field: str, value: str) -> None:
    item = {'itemId': 'item1', 'index': 1, 'state': 'succeeded', 'stage': 'done',
            'sceneName': '<img src=x onerror="window.injected=1">', 'themeLabel': 'Theme', 'viewLabel': 'View'}
    item[field] = value
    batch = {**_history_batch(1), 'items': [item]}
    admin_page.route('**/api/ecommerce-scenes/batches?**', lambda route: route.fulfill(
        json={'items': [batch], 'total': 1, 'offset': 0, 'limit': 15, 'skipped': 0}))
    admin_page.route('**/api/ecommerce-scenes/batches/hist_01', lambda route: route.fulfill(json=batch))
    open_studio(admin_page, admin_server)
    admin_page.locator('[data-batch-id="hist_01"] .history-open-btn').click()
    admin_page.wait_for_function("() => document.querySelector('#blender-gallery .card-stage')")
    assert '失敗' in admin_page.locator('#blender-batch-status').inner_text()
    assert admin_page.locator('#blender-gallery .card-stage').evaluate("el => el.classList.contains('is-failed')")
    assert admin_page.locator('#blender-gallery img[src="x"]').count() == 0
    assert admin_page.evaluate('window.injected || 0') == 0
