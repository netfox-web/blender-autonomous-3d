from concurrent.futures import ThreadPoolExecutor
import hashlib
import multiprocessing
from pathlib import Path
from threading import Barrier
from typing import Any

from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.identity import OperatorShiftService
from fox3d.platform import Platform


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
    platform.pilot.workorders.persist()
    assert client.post(url, headers=owner, json={'idempotencyKey': 'new'}).status_code == 409
    wo['state'] = 'OPEN'
    wo['releaseHash'] = 'stale'
    platform.pilot.workorders.persist()
    assert client.post(url, headers=owner, json={'idempotencyKey': 'same'}).status_code == 409
    assert len(platform.dam.list(tenant_id='tenant-a', kind='traveler')) == 1


def _publisher_worker(root: str, wo_id: str, ready: Any, published: Any) -> None:
    client = TestClient(create_app(Platform(Path(root), mock_blender=True)))
    ready.wait()
    res = client.post(
        f'/api/pilot/work-orders/{wo_id}/traveler/publish',
        headers={'X-Tenant-Id': 'tenant-a'},
        json={'idempotencyKey': 'multiprocess-key'},
    )
    assert res.status_code == 200
    published.put(res.json())


def _downloader_worker(root: str, ready: Any, published: Any, outcome: Any) -> None:
    client = TestClient(create_app(Platform(Path(root), mock_blender=True)))
    ready.wait()
    data = published.get()
    foreign = client.get(data['downloadUrl'], headers={'X-Tenant-Id': 'tenant-b'})
    owner = client.get(data['downloadUrl'], headers={'X-Tenant-Id': 'tenant-a'})
    foreign_after = client.get(data['downloadUrl'], headers={'X-Tenant-Id': 'tenant-b'})
    outcome.put(
        {
            'foreign_status': foreign.status_code,
            'owner_status': owner.status_code,
            'owner_sha256': hashlib.sha256(owner.content).hexdigest(),
            'expected_sha256': data['sha256'],
            'foreign_after_status': foreign_after.status_code,
        }
    )


def test_prestarted_instances_and_processes_share_published_traveler(tmp_path: Path) -> None:
    seed = Platform(tmp_path, mock_blender=True)
    product = seed.kd.build_sku(tenant_id='tenant-a', kind='OPEN_SHELF')
    rel = seed.pilot.open_release(product, tenant_id='tenant-a', family='KD_FURNITURE')
    wo = seed.pilot.workorders.create(tenant_id='tenant-a', release=rel, quantity=1, actor='ops')
    wo_id = wo['workOrderId']
    publish_url = f'/api/pilot/work-orders/{wo_id}/traveler/publish'

    # All instances start before any traveler is published.
    proc_a = Platform(tmp_path, mock_blender=True)
    proc_b = Platform(tmp_path, mock_blender=True)
    proc_c = Platform(tmp_path, mock_blender=True)
    client_a = TestClient(create_app(proc_a))
    client_b = TestClient(create_app(proc_b))
    client_c = TestClient(create_app(proc_c))
    owner = {'X-Tenant-Id': 'tenant-a'}
    other = {'X-Tenant-Id': 'tenant-b'}

    res = client_a.post(publish_url, headers=owner, json={'idempotencyKey': 'shared-instance'})
    assert res.status_code == 200
    data = res.json()
    assert data['assetId'] not in proc_b.dam._index
    assert data['assetId'] not in proc_c.dam._index

    # Foreign tenant hits cold-index instance B before owner ever downloads from B.
    assert client_b.get(data['downloadUrl'], headers=other).status_code == 404
    assert data['assetId'] not in proc_b.dam._index

    download = client_b.get(data['downloadUrl'], headers=owner)
    assert download.status_code == 200
    assert hashlib.sha256(download.content).hexdigest() == data['sha256']
    assert download.headers['cache-control'] == 'private, no-store'
    assert client_b.get(data['downloadUrl'], headers=other).status_code == 404

    # Idempotent retry routed to pre-started instance C reuses persisted DAM asset without regenerating.
    c_wo = proc_c.pilot.workorders.get(wo_id)
    first_op = c_wo['traveler']['steps'][0]['operation']
    c_wo['ops'] = [{'operation': first_op, 'status': 'COMPLETED', 'opId': 'op-1'}]
    assert client_c.post(publish_url, headers=owner, json={'idempotencyKey': 'shared-instance'}).json() == data
    assert hashlib.sha256(client_c.get(data['downloadUrl'], headers=owner).content).hexdigest() == data['sha256']

    # Real OS subprocess verification: process A and process B both start before publication.
    ctx = multiprocessing.get_context('spawn')
    ready = ctx.Barrier(2)
    published = ctx.Queue()
    outcome = ctx.Queue()
    publisher = ctx.Process(target=_publisher_worker, args=(str(tmp_path), wo_id, ready, published))
    downloader = ctx.Process(target=_downloader_worker, args=(str(tmp_path), ready, published, outcome))
    publisher.start()
    downloader.start()
    publisher.join()
    downloader.join()
    assert publisher.exitcode == 0
    assert downloader.exitcode == 0
    result = outcome.get()
    assert result['foreign_status'] == 404
    assert result['owner_status'] == 200
    assert result['owner_sha256'] == result['expected_sha256']
    assert result['foreign_after_status'] == 404


def test_prestarted_worker_reads_current_sources_before_publication(tmp_path: Path) -> None:
    seed = Platform(tmp_path, mock_blender=True)
    product = seed.kd.build_sku(tenant_id='tenant-a', kind='OPEN_SHELF')
    rel = seed.pilot.open_release(product, tenant_id='tenant-a', family='KD_FURNITURE')
    wo = seed.pilot.workorders.create(tenant_id='tenant-a', release=rel, quantity=1, actor='ops')
    worker = Platform(tmp_path, mock_blender=True)
    client = TestClient(create_app(worker))
    url = f"/api/pilot/work-orders/{wo['workOrderId']}/traveler/publish"
    owner = {'X-Tenant-Id': 'tenant-a'}
    body = {'idempotencyKey': 'current'}

    # The worker was started before the other instance persisted invalidation.
    seed.pilot.releases.releases[rel['releaseId']]['stale'] = True
    seed.pilot.releases.persist()
    assert client.post(url, headers=owner, json=body).status_code == 409
    seed.pilot.releases.releases[rel['releaseId']]['stale'] = False
    seed.pilot.releases.cancel(rel['releaseId'], actor='ops')
    assert client.post(url, headers=owner, json=body).status_code == 409
    assert client.post(url, headers={'X-Tenant-Id': 'tenant-b'}, json=body).status_code == 404
    assert not seed.dam.list(tenant_id='tenant-a', kind='traveler')

    # A fresh release and a cancelled work order exercise the other source.
    seed.pilot.releases.releases[rel['releaseId']]['status'] = 'RELEASED_FOR_MANUAL_EXECUTION'
    seed.pilot.releases.persist()
    seed.pilot.workorders.cancel(wo['workOrderId'], actor='ops')
    assert client.post(url, headers=owner, json=body).status_code == 409
    assert not seed.dam.list(tenant_id='tenant-a', kind='traveler')
