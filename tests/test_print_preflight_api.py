import io
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from fox3d import print_assets
from fox3d.print_api import print_router


@pytest.fixture
def setup(tmp_path):
    image = io.BytesIO()
    Image.new('RGB', (1200, 1200), 'red').save(image, format='PNG')
    asset = print_assets.import_asset(tmp_path, 'tenant-a', image.getvalue(), 'image.png')
    app = FastAPI()
    app.include_router(print_router(lambda: SimpleNamespace(root=tmp_path)))
    client = TestClient(app, headers={'X-Tenant-Id': 'tenant-a'})
    body = {'idempotencyKey': 'test-1', 'assetId': asset['id'], 'widthMm': 100, 'heightMm': 100, 'fit': 'CONTAIN'}
    return tmp_path, client, body


def test_replay_concurrent_and_no_job(setup):
    root, client, body = setup
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: client.post('/api/print-workspace/preflight/checks', json=body), range(8)))
    assert all(r.status_code == 200 for r in responses)
    result = responses[0].json()
    assert all(r.json() == result for r in responses)
    assert result['printReady'] and result['printPreflight'] == 'PARTIAL'
    assert result['physicalPrintValidated'] is False
    assert result['artworkPreflight']['completePrintPreflight'] is False
    assert result['surfaceSource'] == 'REQUEST' and result['surface']['keepOuts'] == []
    db = print_assets.workspace(root, 'tenant-a') / 'preflight.sqlite3'
    with sqlite3.connect(db) as con:
        assert con.execute('SELECT count(*) FROM checks').fetchone()[0] == 1
    assert not (print_assets.workspace(root, 'tenant-a') / 'jobs').exists()


def test_tenant_and_validation(setup):
    _, client, body = setup
    url = '/api/print-workspace/preflight/checks'
    assert client.post(url, json=body, headers={'X-Tenant-Id': 'tenant-b'}).status_code == 404
    assert client.post(url, json={**body, 'sku': 'NOT-OWNED'}).status_code == 404
    for update in ({'path': '/tmp/asset'}, {'fit': 'STRETCH'}, {'widthMm': 0}, {'heightMm': None}, {'idempotencyKey': ''}):
        assert client.post(url, json={**body, **update}).status_code == 422
    assert client.post(url, json=None).status_code == 422


def test_keepout_blocks_real_policy(setup, monkeypatch):
    _, client, body = setup
    from fox3d import print_preflight_api as api
    class Store:
        def __init__(self, root): pass
        def connection(self): return sqlite3.connect(':memory:')
        def _read(self, con, tenant, sku): return {'payload': '{}'}
    monkeypatch.setattr(api, 'RecipeWorkbench', Store)
    monkeypatch.setattr(api, 'build_recipe_spec', lambda *a, **kw: {'previewHash': 'x'})
    monkeypatch.setattr(api, 'derive_printable_surfaces', lambda *a, **kw: [{'objectName': '門', 'widthMm': 100, 'heightMm': 100, 'keepOuts': [{'kind': 'HANDLE', 'xMm': 20, 'yMm': 20, 'widthMm': 10, 'heightMm': 10}]}])
    result = client.post('/api/print-workspace/preflight/checks', json={**body, 'sku': 'fixture'}).json()
    assert result['surfaceSource'] == 'RECIPE'
    assert 'BLOCKED_PLACEMENT' in result['blockers']
    assert not result['printReady'] and not result['ok']


def test_real_recipe_tenant_isolation_and_geometry(setup):
    root, client, body = setup
    from fox3d.recipe_workbench import RecipeWorkbench, SaveDraft
    store = RecipeWorkbench(root)
    draft = store.get('tenant-a', 'LI-D40')['draft']
    store.save('tenant-a', SaveDraft.model_validate({'expectedRevision': 0, 'draft': draft}))
    url = '/api/print-workspace/preflight/checks'
    response = client.post(url, json={**body, 'sku': 'LI-D40'})
    assert response.status_code == 200, response.text
    assert response.json()['surfaceSource'] == 'RECIPE'
    assert response.json()['surface']['tenantId'] == 'tenant-a'
    image = io.BytesIO()
    Image.new('RGB', (1200, 1200), 'red').save(image, format='PNG')
    print_assets.import_asset(root, 'tenant-b', image.getvalue(), 'image.png')
    assert client.post(url, headers={'X-Tenant-Id': 'tenant-b'}, json={**body, 'sku': 'LI-D40'}).status_code == 404
