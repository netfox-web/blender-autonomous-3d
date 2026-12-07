from concurrent.futures import ThreadPoolExecutor
import hashlib
import multiprocessing
from pathlib import Path
from threading import Barrier, Event
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from fox3d.api import create_app
from fox3d.identity import OperatorShiftService
import fox3d.pilot_identity_api as pilot_identity_api
from fox3d.mfg_release import product_snapshot
from fox3d.platform import Platform
from fox3d.storelock import FileLock
from fox3d.traveler import store_traveler as real_store_traveler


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


def _setup_publish_fixture(tmp_path: Path) -> tuple[Platform, dict[str, Any], dict[str, Any], dict[str, Any]]:
    seed = Platform(tmp_path, mock_blender=True)
    product = seed.kd.build_sku(tenant_id='tenant-a', kind='OPEN_SHELF')
    rel = seed.pilot.open_release(product, tenant_id='tenant-a', family='KD_FURNITURE')
    wo = seed.pilot.workorders.create(tenant_id='tenant-a', release=rel, quantity=1, actor='ops')
    return seed, product, rel, wo


@pytest.mark.parametrize(
    'invalidation_kind',
    ['workorder_cancel', 'workorder_reject', 'release_cancel', 'release_refresh_stale', 'release_supersede'],
)
def test_publish_holds_source_locks_across_read_validate_and_store(
    tmp_path: Path, invalidation_kind: str
) -> None:
    seed, product, rel, wo = _setup_publish_fixture(tmp_path)
    wo_id = wo['workOrderId']
    worker = Platform(tmp_path, mock_blender=True)
    worker_client = TestClient(create_app(worker))
    seed_client = TestClient(create_app(seed))
    publish_url = f'/api/pilot/work-orders/{wo_id}/traveler/publish'
    owner = {'X-Tenant-Id': 'tenant-a'}
    other = {'X-Tenant-Id': 'tenant-b'}

    entered_store = Event()
    allow_store = Event()
    invalidator_started = Event()
    invalidation_done = Event()
    timeline: list[str] = []

    def gated_store(pilot: Any, packet: dict[str, Any], *, asset_id: str | None = None) -> dict[str, Any]:
        timeline.append('before_store')
        entered_store.set()
        assert allow_store.wait(timeout=15)
        res = real_store_traveler(pilot, packet, asset_id=asset_id)
        timeline.append('after_store')
        return res

    def run_publish() -> Any:
        return worker_client.post(publish_url, headers=owner, json={'idempotencyKey': 'lock-span'})

    def run_invalidation() -> None:
        invalidator_started.set()
        if invalidation_kind == 'workorder_cancel':
            seed.pilot.workorders.cancel(wo_id, actor='ops')
        elif invalidation_kind == 'workorder_reject':
            res = seed_client.post(
                f'/api/pilot/workorders/{wo_id}/reject',
                headers=owner,
                json={'reason': 'defect'},
            )
            assert res.status_code == 200
        elif invalidation_kind == 'release_cancel':
            seed.pilot.releases.cancel(rel['releaseId'], actor='ops')
        elif invalidation_kind == 'release_refresh_stale':
            stale_snap = {**rel['snapshot'], 'engineeringHash': 'changed-engineering-hash'}
            seed.pilot.releases.refresh_stale(rel['releaseId'], stale_snap)
        else:
            new_snap = product_snapshot({**product, 'engineeringHash': 'superseded-hash'}, family='KD_FURNITURE')
            seed.pilot.releases.supersede(rel['releaseId'], new_snap, actor='ops', tenant_id='tenant-a')
        timeline.append('invalidation_done')
        invalidation_done.set()

    with patch.object(pilot_identity_api, 'store_traveler', side_effect=gated_store):
        with ThreadPoolExecutor(max_workers=2) as pool:
            pub_fut = pool.submit(run_publish)
            assert entered_store.wait(timeout=15)
            # Both source locks must stay held until store_traveler finishes.
            assert not FileLock(tmp_path / 'workorders' / 'workorders.lock').try_acquire()
            assert not FileLock(tmp_path / 'releases' / 'releases.lock').try_acquire()

            inv_fut = pool.submit(run_invalidation)
            assert invalidator_started.wait(timeout=15)
            assert not invalidation_done.wait(timeout=0.05)

            allow_store.set()
            pub_res = pub_fut.result(timeout=15)
            inv_fut.result(timeout=15)

    assert pub_res.status_code == 200
    assert timeline == ['before_store', 'after_store', 'invalidation_done']
    data = pub_res.json()
    assert worker_client.post(publish_url, headers=owner, json={'idempotencyKey': 'after'}).status_code == 409
    assert worker_client.post(publish_url, headers=owner, json={'idempotencyKey': 'lock-span'}).status_code == 409
    assert worker_client.post(publish_url, headers=other, json={'idempotencyKey': 'after'}).status_code == 404
    assert worker_client.get(data['downloadUrl'], headers=other).status_code == 404


@pytest.mark.parametrize('invalidation_kind', ['workorder_cancel', 'release_cancel'])
def test_invalidation_in_progress_blocks_publish_before_persist(
    tmp_path: Path, invalidation_kind: str
) -> None:
    seed, _, rel, wo = _setup_publish_fixture(tmp_path)
    wo_id = wo['workOrderId']
    worker = Platform(tmp_path, mock_blender=True)
    worker_client = TestClient(create_app(worker))
    publish_url = f'/api/pilot/work-orders/{wo_id}/traveler/publish'
    owner = {'X-Tenant-Id': 'tenant-a'}

    cancel_before_persist = Event()
    publish_started = Event()

    if invalidation_kind == 'workorder_cancel':
        target_svc: Any = seed.pilot.workorders
    else:
        target_svc = seed.pilot.releases
    real_persist = target_svc.persist
    gated = False

    def gated_persist() -> None:
        nonlocal gated
        if not gated:
            gated = True
            cancel_before_persist.set()
            assert publish_started.wait(timeout=15)
        real_persist()

    def run_cancel() -> None:
        if invalidation_kind == 'workorder_cancel':
            seed.pilot.workorders.cancel(wo_id, actor='ops')
        else:
            seed.pilot.releases.cancel(rel['releaseId'], actor='ops')

    def run_publish() -> Any:
        publish_started.set()
        return worker_client.post(publish_url, headers=owner, json={'idempotencyKey': 'during-cancel'})

    with patch.object(target_svc, 'persist', side_effect=gated_persist):
        with ThreadPoolExecutor(max_workers=2) as pool:
            cancel_fut = pool.submit(run_cancel)
            assert cancel_before_persist.wait(timeout=15)
            pub_fut = pool.submit(run_publish)
            cancel_fut.result(timeout=15)
            pub_res = pub_fut.result(timeout=15)

    assert pub_res.status_code == 409
    assert not seed.dam.list(tenant_id='tenant-a', kind='traveler')
    assert not worker.dam.list(tenant_id='tenant-a', kind='traveler')


def _interleaved_publisher_worker(
    root: str,
    wo_id: str,
    entered_store: Any,
    allow_store: Any,
    events: Any,
) -> None:
    client = TestClient(create_app(Platform(Path(root), mock_blender=True)))

    def gated_store(pilot: Any, packet: dict[str, Any], *, asset_id: str | None = None) -> dict[str, Any]:
        entered_store.set()
        assert allow_store.wait(timeout=15)
        res = real_store_traveler(pilot, packet, asset_id=asset_id)
        events.put(('store_done', None, None))
        return res

    with patch.object(pilot_identity_api, 'store_traveler', side_effect=gated_store):
        res = client.post(
            f'/api/pilot/work-orders/{wo_id}/traveler/publish',
            headers={'X-Tenant-Id': 'tenant-a'},
            json={'idempotencyKey': 'subproc-interleave'},
        )
    events.put(('publish_done', res.status_code, res.json()))


def _interleaved_invalidator_worker(
    root: str,
    kind: str,
    target_id: str,
    entered_store: Any,
    cancel_started: Any,
    events: Any,
) -> None:
    plat = Platform(Path(root), mock_blender=True)
    assert entered_store.wait(timeout=15)
    cancel_started.set()
    if kind == 'workorder_cancel':
        plat.pilot.workorders.cancel(target_id, actor='ops')
    else:
        plat.pilot.releases.cancel(target_id, actor='ops')
    events.put(('invalidation_done', None, None))


@pytest.mark.parametrize('invalidation_kind', ['workorder_cancel', 'release_cancel'])
def test_subprocess_publish_and_invalidation_interleaving_barrier(
    tmp_path: Path, invalidation_kind: str
) -> None:
    _, _, rel, wo = _setup_publish_fixture(tmp_path)
    wo_id = wo['workOrderId']
    target_id = wo_id if invalidation_kind == 'workorder_cancel' else rel['releaseId']

    ctx = multiprocessing.get_context('spawn')
    entered_store = ctx.Event()
    allow_store = ctx.Event()
    cancel_started = ctx.Event()
    events = ctx.Queue()

    pub = ctx.Process(
        target=_interleaved_publisher_worker,
        args=(str(tmp_path), wo_id, entered_store, allow_store, events),
    )
    inv = ctx.Process(
        target=_interleaved_invalidator_worker,
        args=(str(tmp_path), invalidation_kind, target_id, entered_store, cancel_started, events),
    )
    pub.start()
    inv.start()
    try:
        assert entered_store.wait(timeout=15)
        assert cancel_started.wait(timeout=15)
        assert not FileLock(tmp_path / 'workorders' / 'workorders.lock').try_acquire()
        assert not FileLock(tmp_path / 'releases' / 'releases.lock').try_acquire()
        assert events.empty()
        allow_store.set()
        pub.join(timeout=15)
        inv.join(timeout=15)
    finally:
        allow_store.set()
        if pub.is_alive():
            pub.terminate()
        if inv.is_alive():
            inv.terminate()

    assert pub.exitcode == 0
    assert inv.exitcode == 0

    observed = [events.get(timeout=5) for _ in range(3)]
    names = [row[0] for row in observed]
    assert names.index('store_done') < names.index('invalidation_done')
    pub_row = next(row for row in observed if row[0] == 'publish_done')
    assert pub_row[1] == 200
    data = pub_row[2]

    verifier = TestClient(create_app(Platform(tmp_path, mock_blender=True)))
    owner = {'X-Tenant-Id': 'tenant-a'}
    other = {'X-Tenant-Id': 'tenant-b'}
    dl = verifier.get(data['downloadUrl'], headers=owner)
    assert dl.status_code == 200
    assert hashlib.sha256(dl.content).hexdigest() == data['sha256']
    assert verifier.get(data['downloadUrl'], headers=other).status_code == 404
    assert verifier.post(
        f'/api/pilot/work-orders/{wo_id}/traveler/publish',
        headers=owner,
        json={'idempotencyKey': 'after-subproc'},
    ).status_code == 409
    assert verifier.post(
        f'/api/pilot/work-orders/{wo_id}/traveler/publish',
        headers=owner,
        json={'idempotencyKey': 'subproc-interleave'},
    ).status_code == 409


def _barrier_publisher_worker(root: str, wo_id: str, ready: Any, outcome: Any) -> None:
    client = TestClient(create_app(Platform(Path(root), mock_blender=True)))
    ready.wait(timeout=15)
    res = client.post(
        f'/api/pilot/work-orders/{wo_id}/traveler/publish',
        headers={'X-Tenant-Id': 'tenant-a'},
        json={'idempotencyKey': 'barrier-race'},
    )
    outcome.put((res.status_code, res.json()))


def _barrier_invalidator_worker(root: str, kind: str, target_id: str, ready: Any) -> None:
    plat = Platform(Path(root), mock_blender=True)
    ready.wait(timeout=15)
    if kind == 'workorder_cancel':
        plat.pilot.workorders.cancel(target_id, actor='ops')
    else:
        plat.pilot.releases.cancel(target_id, actor='ops')


@pytest.mark.parametrize('invalidation_kind', ['workorder_cancel', 'release_cancel'])
def test_subprocess_barrier_race_never_publishes_after_invalidation(
    tmp_path: Path, invalidation_kind: str
) -> None:
    _, _, rel, wo = _setup_publish_fixture(tmp_path)
    wo_id = wo['workOrderId']
    target_id = wo_id if invalidation_kind == 'workorder_cancel' else rel['releaseId']

    ctx = multiprocessing.get_context('spawn')
    ready = ctx.Barrier(2)
    outcome = ctx.Queue()
    pub = ctx.Process(target=_barrier_publisher_worker, args=(str(tmp_path), wo_id, ready, outcome))
    inv = ctx.Process(target=_barrier_invalidator_worker, args=(str(tmp_path), invalidation_kind, target_id, ready))
    pub.start()
    inv.start()
    pub.join(timeout=15)
    inv.join(timeout=15)
    assert pub.exitcode == 0
    assert inv.exitcode == 0

    status, payload = outcome.get(timeout=5)
    assert status in {200, 409}

    fresh = Platform(tmp_path, mock_blender=True)
    client = TestClient(create_app(fresh))
    owner = {'X-Tenant-Id': 'tenant-a'}
    other = {'X-Tenant-Id': 'tenant-b'}
    if status == 409:
        assert not fresh.dam.list(tenant_id='tenant-a', kind='traveler')
    else:
        dl = client.get(payload['downloadUrl'], headers=owner)
        assert dl.status_code == 200
        assert hashlib.sha256(dl.content).hexdigest() == payload['sha256']
        assert client.get(payload['downloadUrl'], headers=other).status_code == 404

    assert client.post(
        f'/api/pilot/work-orders/{wo_id}/traveler/publish',
        headers=owner,
        json={'idempotencyKey': 'barrier-race'},
    ).status_code == 409
    assert client.post(
        f'/api/pilot/work-orders/{wo_id}/traveler/publish',
        headers=owner,
        json={'idempotencyKey': 'post-barrier'},
    ).status_code == 409
