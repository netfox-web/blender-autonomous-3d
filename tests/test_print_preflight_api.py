import io
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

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
    monkeypatch.setattr(api, 'build_recipe_spec', lambda *a, **kw: {'previewHash': 'x', 'components': []})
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
    assert response.json()['surface']['widthMm'] == pytest.approx(381)
    assert response.json()['surface']['heightMm'] == pytest.approx(276.25)
    assert response.json()['placement']['widthMm'] == pytest.approx(276.25)
    assert response.json()['placement']['heightMm'] == pytest.approx(276.25)
    image = io.BytesIO()
    Image.new('RGB', (1200, 1200), 'red').save(image, format='PNG')
    print_assets.import_asset(root, 'tenant-b', image.getvalue(), 'image.png')
    assert client.post(url, headers={'X-Tenant-Id': 'tenant-b'}, json={**body, 'sku': 'LI-D40'}).status_code == 404


def test_doorless_recipe_uses_physical_top_axes(setup):
    root, client, body = setup
    from fox3d.recipe_3d import build_recipe_spec
    from fox3d.recipe_workbench import RecipeWorkbench, SaveDraft
    store = RecipeWorkbench(root)
    draft = store.get('tenant-a', 'MY-012')['draft']
    draft['values']['depthMm']['value'] = 800
    store.save('tenant-a', SaveDraft.model_validate({'expectedRevision': 0, 'draft': draft}))
    top = next(p for p in build_recipe_spec(draft)['components'] if p['role'] == 'top')
    response = client.post('/api/print-workspace/preflight/checks', json={**body, 'sku': 'MY-012'})
    assert response.status_code == 200, response.text
    surface = response.json()['surface']
    assert surface['widthMm'] == pytest.approx(top['size'][0] * 1000)
    assert surface['heightMm'] == pytest.approx(top['size'][1] * 1000)


@pytest.mark.parametrize('rotation', [0, 90, 180, 270])
@pytest.mark.parametrize('fit', ['CONTAIN', 'COVER'])
def test_pdf_page_rotation_affects_placement(tmp_path, rotation, fit):
    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=200)
    page.rotate(rotation)
    raw = io.BytesIO()
    writer.write(raw)
    asset = print_assets.import_asset(tmp_path, 'tenant-a', raw.getvalue(), 'art.pdf')
    app = FastAPI()
    app.include_router(print_router(lambda: SimpleNamespace(root=tmp_path)))
    client = TestClient(app, headers={'X-Tenant-Id': 'tenant-a'})
    body = {'idempotencyKey': 'pdf', 'assetId': asset['id'], 'widthMm': 100, 'heightMm': 100, 'fit': fit}
    response = client.post('/api/print-workspace/preflight/checks', json=body)
    assert response.status_code == 200, response.text
    placement = response.json()['placement']
    long_side = 100 if fit == 'CONTAIN' else 200
    short_side = 50 if fit == 'CONTAIN' else 100
    expected = (long_side, short_side) if rotation in (90, 270) else (short_side, long_side)
    assert (placement['widthMm'], placement['heightMm']) == pytest.approx(expected)


def _client_with_image(tmp_path, image_format: str):
    image = io.BytesIO()
    Image.new('RGB', (1200, 1200), 'red').save(image, format=image_format)
    ext = {'PNG': 'png', 'JPEG': 'jpg', 'TIFF': 'tif'}[image_format]
    asset = print_assets.import_asset(tmp_path, 'tenant-a', image.getvalue(), f'image.{ext}')
    app = FastAPI()
    app.include_router(print_router(lambda: SimpleNamespace(root=tmp_path)))
    client = TestClient(app, headers={'X-Tenant-Id': 'tenant-a'})
    body = {'idempotencyKey': f'format-{image_format}', 'assetId': asset['id'], 'widthMm': 100, 'heightMm': 100, 'fit': 'CONTAIN'}
    return client, body


@pytest.mark.parametrize('image_format', ['PNG', 'JPEG', 'TIFF'])
def test_imported_raster_formats_preflight_print_ready(tmp_path, image_format):
    client, body = _client_with_image(tmp_path, image_format)
    response = client.post('/api/print-workspace/preflight/checks', json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload['printReady'] is True
    assert payload['artworkPreflight']['ok'] is True
    assert 'unknown_format' not in payload['artworkPreflight']['findings']


def test_idempotency_rejects_changed_request(setup):
    _, client, body = setup
    url = '/api/print-workspace/preflight/checks'
    first = client.post(url, json=body)
    assert first.status_code == 200
    replay = client.post(url, json=body)
    assert replay.status_code == 200
    assert replay.json() == first.json()
    conflict = client.post(url, json={**body, 'widthMm': 1000})
    assert conflict.status_code == 409


def test_idempotency_conflict_parallel_retries(setup):
    _, client, body = setup
    url = '/api/print-workspace/preflight/checks'
    assert client.post(url, json=body).status_code == 200
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(
            lambda _: client.post(url, json={**body, 'assetId': 'b' * 64}).status_code,
            range(4),
        ))
    assert all(code == 409 for code in outcomes)
