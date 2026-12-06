from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.identity import OperatorShiftService


def test_identity_lifecycle_and_concurrency(platform):
    client = TestClient(create_app(platform))
    h = {'X-Tenant-Id': 'tenant-a'}
    other = {'X-Tenant-Id': 'tenant-b'}
    base = '/api/pilot/operator'
    def concurrent(path, body):
        barrier = Barrier(4)
        def run(_):
            barrier.wait()
            return client.post(path, headers=h, json=body)
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(run, range(4)))
    ops = concurrent(base + '/operators', {'displayName': 'Ada', 'idempotencyKey': 'register'})
    assert all(r.status_code == 200 for r in ops)
    oid = ops[0].json()['operatorId']
    assert {r.json()['operatorId'] for r in ops} == {oid}
    assert len(platform.pilot.identity.operators) == 1
    assert client.get(base + '/operators/' + oid, headers=other).status_code == 404
    assert client.get(base + '/operators', headers=other).json()['items'] == []
    assert client.post(base + '/operators', headers=h, json={'displayName': 'Other', 'idempotencyKey': 'register'}).status_code == 409
    body = {'operatorId': oid, 'stationId': 'station', 'idempotencyKey': 'open'}
    opened = concurrent(base + '/shifts', body)
    assert all(r.status_code == 200 for r in opened)
    sid = opened[0].json()['shiftId']
    assert {r.json()['shiftId'] for r in opened} == {sid}
    assert len(platform.pilot.identity.shifts) == 1
    assert client.get(base + '/shifts', headers=other).json()['items'] == []
    assert client.post(base + '/shifts/' + sid + '/close', headers=other, json={'operatorId': oid}).status_code == 404
    op2 = client.post(base + '/operators', headers=h, json={'displayName': 'Bob', 'idempotencyKey': 'bob'}).json()
    assert client.post(base + '/shifts/' + sid + '/close', headers=h, json={'operatorId': op2['operatorId']}).status_code == 409
    assert client.post(base + '/shifts/' + sid + '/close', headers=h, json={'operatorId': oid}).json()['status'] == 'CLOSED'
    assert OperatorShiftService(platform.pilot.identity.root).get_shift(sid, tenant_id='tenant-a')['status'] == 'CLOSED'
    assert client.post(base + '/shifts', headers=h, json=body).status_code == 409
    client.post(base + '/operators/' + oid + '/enabled', headers=h, json={'enabled': False})
    assert client.post(base + '/shifts', headers=h, json={**body, 'idempotencyKey': 'new'}).status_code == 409


def test_validation_and_traveler(platform):
    client = TestClient(create_app(platform))
    h = {'X-Tenant-Id': 'tenant-a'}
    url = '/api/pilot/operator/operators'
    for body in ({}, {'displayName': ' ', 'idempotencyKey': 'x'},
                 {'displayName': 'x' * 121, 'idempotencyKey': 'x'}, None):
        assert client.post(url, headers=h, json=body).status_code == 422
    assert client.post(url, headers=h, content='{', ).status_code == 422
    product = platform.kd.build_sku(tenant_id='tenant-a', kind='OPEN_SHELF')
    rel = platform.pilot.open_release(product, tenant_id='tenant-a', family='KD_FURNITURE')
    wo = platform.pilot.workorders.create(tenant_id='tenant-a', release=rel, quantity=1, actor='ops')
    path = '/api/pilot/work-orders/' + wo['workOrderId'] + '/traveler'
    assert client.get(path, headers={'X-Tenant-Id': 'tenant-b'}).status_code == 404
    packet = client.get(path, headers=h).json()
    assert packet['valid'] and not packet['stale'] and packet['authorizesOperation'] is False
    assert 'html' not in packet
    wo['releaseHash'] = 'different'
    packet = client.get(path, headers=h).json()
    assert packet['stale'] and not packet['valid']


def test_traveler_publication_is_idempotent_and_tenant_scoped(platform):
    client = TestClient(create_app(platform))
    owner = {'X-Tenant-Id': 'tenant-a'}
    other = {'X-Tenant-Id': 'tenant-b'}
    product = platform.kd.build_sku(tenant_id='tenant-a', kind='OPEN_SHELF')
    rel = platform.pilot.open_release(product, tenant_id='tenant-a', family='KD_FURNITURE')
    wo = platform.pilot.workorders.create(tenant_id='tenant-a', release=rel, quantity=1, actor='ops')
    url = '/api/pilot/work-orders/' + wo['workOrderId'] + '/traveler/publish'
    for body in (None, {}, {'idempotencyKey': ''}, {'idempotencyKey': None}, {'idempotencyKey': 'x' * 201}):
        assert client.post(url, headers=owner, json=body).status_code == 422
    assert client.post(url, headers=other, json={'idempotencyKey': 'same'}).status_code == 404
    barrier = Barrier(4)
    def publish(_):
        barrier.wait()
        return client.post(url, headers=owner, json={'idempotencyKey': 'same'})
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(publish, range(4)))
    assert all(r.status_code == 200 for r in results)
    data = results[0].json()
    assert all(r.json() == data for r in results)
    assets = platform.dam.list(tenant_id='tenant-a', kind='traveler')
    assert len(assets) == 1 and assets[0].asset_id == data['assetId']
    download = client.get(data['downloadUrl'], headers=owner)
    import hashlib
    assert download.status_code == 200
    assert hashlib.sha256(download.content).hexdigest() == data['sha256']
    assert client.get(data['downloadUrl'], headers=other).status_code == 404
    # Simulate a second worker whose in-memory DAM index predates publication.
    platform.dam._index.pop(data['assetId'])
    assert client.post(url, headers=owner, json={'idempotencyKey': 'same'}).json() == data
    wo['state'] = 'BLOCKED'
    assert client.post(url, headers=owner, json={'idempotencyKey': 'new'}).status_code == 409
    wo['state'] = 'OPEN'
    wo['releaseHash'] = 'stale'
    assert client.post(url, headers=owner, json={'idempotencyKey': 'same'}).status_code == 409
    assert len(platform.dam.list(tenant_id='tenant-a', kind='traveler')) == 1
