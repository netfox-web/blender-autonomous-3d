from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fox3d.inventory import MaterialLotRegistry
from fox3d.nesting_compare_api import comparison_router
from fox3d.nesting_v3 import NestingV3


@pytest.fixture
def client(tmp_path):
    platform = SimpleNamespace(root=tmp_path, lots=MaterialLotRegistry(tmp_path / 'lots'))
    app = FastAPI()
    app.include_router(comparison_router(lambda: platform))
    return TestClient(app, headers={'X-Tenant-Id': 'alpha'})


@pytest.fixture
def body():
    return {'panels': [{'length': 600, 'width': 400, 'quantity': 3}],
            'sheet': {'length': 2440, 'width': 1220, 'thickness': 18},
            'kerfMm': 4, 'seed': 'repeat', 'objective': 'multi', 'idempotencyKey': 'one'}


def test_comparison_deterministic_and_tenant_scoped(client, body):
    first = client.post('/api/nesting/comparisons', json=body)
    assert first.status_code == 200
    a = first.json()
    assert a['candidatesEvaluated'] == 8
    assert a['configHash'] and a['liveMachineControl'] is False and a['notCamDriver'] is True
    assert all(a[k]['scored'] is not None and a[k]['nestingHash'] for k in ('baseline', 'v3'))
    assert client.post('/api/nesting/comparisons', json=body).json() == a
    body['idempotencyKey'] = 'two'
    b = client.post('/api/nesting/comparisons', json=body).json()
    assert b['configHash'] == a['configHash']
    assert [b[k]['nestingHash'] for k in ('baseline', 'v3')] == [a[k]['nestingHash'] for k in ('baseline', 'v3')]
    body['seed'] = 'other'
    body['idempotencyKey'] = 'three'
    assert client.post('/api/nesting/comparisons', json=body).json()['configHash'] != a['configHash']
    assert len(client.get('/api/nesting/comparisons').json()['items']) == 3
    assert client.get('/api/nesting/comparisons', headers={'X-Tenant-Id': 'beta'}).json()['items'] == []
    body['tenantId'] = 'beta'
    assert client.post('/api/nesting/comparisons', json=body).status_code == 403


def test_concurrent_retries_calculate_once(client, body, monkeypatch):
    calls = []
    original = NestingV3.nest_parts
    def counted(self, *args, **kwargs):
        calls.append(1)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(NestingV3, 'nest_parts', counted)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post('/api/nesting/comparisons', json=body), range(2)))
    assert all(r.status_code == 200 for r in responses)
    assert responses[0].json() == responses[1].json()
    assert len(calls) == 1
    assert len(client.get('/api/nesting/comparisons').json()['items']) == 1
    body['seed'] = 'changed'
    assert client.post('/api/nesting/comparisons', json=body).status_code == 409


@pytest.mark.parametrize('edit', [
    lambda b: b.update(panels=[]),
    lambda b: b.update(panels=None),
    lambda b: b.update(panels=[{'length': -1, 'width': 4}]),
    lambda b: b.update(panels=[{'length': 1, 'width': 4, 'quantity': 65}]),
    lambda b: b.update(panels=[{'length': 1, 'width': 4}] * 65),
    lambda b: b['sheet'].update(length=0),
    lambda b: b['sheet'].update(thickness=5001),
    lambda b: b.update(kerfMm=-1),
    lambda b: b.update(objective='unknown'),
    lambda b: b.update(idempotencyKey=' '),
])
def test_invalid_input(client, body, edit):
    edit(body)
    assert client.post('/api/nesting/comparisons', json=body).status_code == 422


def test_nonfinite_input(client, body):
    import json
    body['sheet']['length'] = float('nan')
    response = client.post('/api/nesting/comparisons', content=json.dumps(body), headers={'Content-Type': 'application/json'})
    assert response.status_code == 422


def test_conservation_preserves_failure_and_tenant(client):
    # Verify actual registry scopes rows, and a failed registry result remains failed.
    assert client.get('/api/materials/conservation').json() == {'ok': True, 'lots': []}
    # A separate provider makes the tenant passed to conservation observable.
    seen = []
    lots = SimpleNamespace(conservation_ok=lambda *, tenant_id: seen.append(tenant_id) or {'ok': False, 'lots': []})
    app = FastAPI(); app.include_router(comparison_router(lambda: SimpleNamespace(lots=lots)))
    other = TestClient(app, headers={'X-Tenant-Id': 'beta'})
    assert other.get('/api/materials/conservation').json()['ok'] is False
    assert seen == ['beta']


def test_comparison_has_no_wall_clock_cutoff(client, body, monkeypatch):
    import fox3d.nesting_v3 as module
    ticks = iter(range(1000))
    monkeypatch.setattr(module.time, 'perf_counter', lambda: next(ticks))
    assert client.post('/api/nesting/comparisons', json=deepcopy(body)).json()['candidatesEvaluated'] == 8


def test_real_conservation_is_tenant_scoped(tmp_path):
    lots = MaterialLotRegistry(tmp_path / 'lots')
    a = lots.create(tenant_id='alpha', material='WOOD_WHITE', thickness=18)
    b = lots.create(tenant_id='beta', material='WOOD_WHITE', thickness=18)
    app = FastAPI()
    app.include_router(comparison_router(lambda: SimpleNamespace(lots=lots)))
    client = TestClient(app)
    for tenant, own, other in [('alpha', a, b), ('beta', b, a)]:
        result = client.get('/api/materials/conservation', headers={'X-Tenant-Id': tenant}).json()
        assert result['ok'] is True
        assert len(result['lots']) == 1
        assert own['lotId'] in str(result) and other['lotId'] not in str(result)


@pytest.mark.parametrize(('sheet_grain', 'part_grain', 'rotated'), [
    ('length', 'length', False), ('length', 'width', True),
    ('width', 'length', True), ('width', 'width', False),
])
def test_sheet_and_part_grain_axes_align(client, body, sheet_grain, part_grain, rotated):
    body['sheet'].update(length=200, width=200, grain=sheet_grain)
    body['panels'] = [{'length': 150, 'width': 50, 'grain': part_grain}]
    result = client.post('/api/nesting/comparisons', json=body).json()
    for name in ('baseline', 'v3'):
        placement = result[name]['sheets'][0]['placements'][0]
        assert placement['rotated'] is rotated
        assert (placement['w'], placement['h']) == ((50, 150) if rotated else (150, 50))


def test_width_grain_rejects_part_that_only_fits_unrotated(client, body):
    body['sheet'].update(length=200, width=100, grain='width')
    body['panels'] = [{'length': 150, 'width': 50, 'grain': 'length'}]
    result = client.post('/api/nesting/comparisons', json=body).json()
    for name in ('baseline', 'v3'):
        assert result[name]['unplaceable']
        assert not result[name]['sheets']
        assert result[name]['scored']['veto'] is True
