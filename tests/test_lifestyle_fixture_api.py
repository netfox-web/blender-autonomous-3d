from concurrent.futures import ThreadPoolExecutor
from threading import Lock

from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.generative_gateway import FixtureCandidateAdapter

BASE = '/api/readiness/lifestyle-fixtures/requests'
A = {'X-Tenant-Id': 'tenant-a'}
B = {'X-Tenant-Id': 'tenant-b'}


def test_fixture_requests(platform, monkeypatch):
    pack = {'tenantId': 'tenant-a', 'renderPackId': 'pack', 'engineeringHash': 'eng',
            'expectedIdentity': {'engineeringHash': 'eng'}}
    platform.lifestyle_store.save_pack(pack)
    client = TestClient(create_app(platform))
    payload = {'renderPackId': 'pack', 'briefId': 'CHILD_ROOM', 'idempotencyKey': 'once'}
    calls = []
    lock = Lock()
    original = FixtureCandidateAdapter.generate
    def counted(self, **kwargs):
        with lock:
            calls.append(1)
        return original(self, **kwargs)
    monkeypatch.setattr(FixtureCandidateAdapter, 'generate', counted)
    assert client.post(BASE, headers=B, json=payload).status_code == 404
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: client.post(BASE, headers=A, json=payload), range(4)))
    assert all(r.status_code == 200 for r in responses)
    result = responses[0].json()
    assert all(r.json() == result for r in responses)
    assert len(calls) == 1 and len(result['candidateHash']) == 64
    assert result['status'] == 'FIXTURE' and result['qaStatus'] == 'APPROVED_FOR_ASSET_REVIEW'
    assert result['liveProviderReady'] is False and result['commercialAssetProductionReady'] is False
    assert client.post(BASE, headers=A, json={**payload, 'briefId': 'ENTRYWAY'}).status_code == 409
    assert client.get(BASE + '/' + result['requestId'], headers=B).status_code == 404
    assert client.get(BASE, headers=B).json()['items'] == []
    assert client.get(BASE, headers=A, params={'limit': 1}).json()['items'] == [result]
    assert client.get(BASE, headers=A, params={'offset': 1}).json()['items'] == []
    for bad in ({}, None, [], {**payload, 'briefId': 'BAD'}, {**payload, 'idempotencyKey': ''}):
        assert client.post(BASE, headers=A, json=bad).status_code == 422
    assert client.get(BASE, headers=A, params={'limit': 0}).status_code == 422


def test_tampered_pack_and_gateway_rejection(platform, monkeypatch):
    client = TestClient(create_app(platform))
    pack = {'tenantId': 'tenant-a', 'renderPackId': 'p', 'engineeringHash': 'changed',
            'expectedIdentity': {'engineeringHash': 'original'}}
    platform.lifestyle_store.save_pack(pack)
    payload = {'renderPackId': 'p', 'briefId': 'ENTRYWAY', 'idempotencyKey': 'one'}
    assert client.post(BASE, headers=A, json=payload).status_code == 409
    pack.update(renderPackId='good', engineeringHash='original')
    platform.lifestyle_store.save_pack(pack)
    def broken(self, **kwargs):
        raise ValueError('private detail')
    monkeypatch.setattr(FixtureCandidateAdapter, 'generate', broken)
    result = client.post(BASE, headers=A, json={**payload, 'renderPackId': 'good'}).json()
    assert result['qaStatus'] == 'REJECT_MISSING_EVIDENCE' and result['truthLabel'] == 'BLOCKED'
    assert result['candidateHash'] is None and 'private detail' not in str(result)


def test_generated_product_truth_pack_is_available(platform):
    from fox3d.product_truth import run_phase_841_scenario

    pack = run_phase_841_scenario(platform, tenant_id='tenant-a')['pack']
    client = TestClient(create_app(platform))
    response = client.post(BASE, headers=A, json={'renderPackId': pack['renderPackId'],
        'briefId': 'ENTRYWAY', 'idempotencyKey': 'generated'})
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'FIXTURE'
    assert client.post(BASE, headers=B, json={'renderPackId': pack['renderPackId'],
        'briefId': 'ENTRYWAY', 'idempotencyKey': 'generated'}).status_code == 404


def _incomplete_product_truth_pack(platform):
    pack = platform.product_truth.build_pack(
        tenant_id='tenant-a',
        placement={},
        engineering={'engineeringHash': 'eng-only'},
        outputs={},
        camera={},
        scene={},
        used_mock=True,
    )
    assert pack['ok'] is False
    for code in (
        'missing_artworkHash',
        'missing_placementHash',
        'missing_cameraRecipeHash',
        'missing_sceneRecipeHash',
        'missing_aov_beauty',
        'missing_aov_depth',
        'missing_aov_normal',
        'missing_aov_product_mask',
        'missing_aov_artwork_mask',
        'missing_aov_alpha',
    ):
        assert code in pack['acceptanceFailures']
    return pack


def test_failed_product_truth_pack_is_not_approved(platform, monkeypatch):
    pack = _incomplete_product_truth_pack(platform)
    client = TestClient(create_app(platform))
    payload = {'renderPackId': pack['renderPackId'], 'briefId': 'CHILD_ROOM', 'idempotencyKey': 'failed'}
    assert client.post(BASE, headers=A, json=payload).status_code == 404
    calls = []
    original = FixtureCandidateAdapter.generate

    def counted(self, **kwargs):
        calls.append(1)
        return original(self, **kwargs)

    monkeypatch.setattr(FixtureCandidateAdapter, 'generate', counted)
    platform.lifestyle_store.save_pack(pack)
    rejected = client.post(BASE, headers=A, json=payload)
    assert rejected.status_code == 409
    assert rejected.json().get('qaStatus') != 'APPROVED_FOR_ASSET_REVIEW'
    assert rejected.json().get('status') != 'FIXTURE'
    assert 'missing_artworkHash' not in rejected.text
    assert calls == []
    assert client.post(BASE, headers=A, json=payload).status_code == 409
    assert client.get(BASE, headers=A).json()['items'] == []
    assert client.post(BASE, headers=B, json={**payload, 'idempotencyKey': 'other-tenant'}).status_code == 404
    forged = {**pack, 'ok': True, 'acceptanceFailures': [], 'renderPackId': 'forged-ok'}
    for field in ('artworkHash', 'placementHash', 'finalUvHash', 'cameraRecipeHash', 'sceneRecipeHash'):
        forged[field] = 'forged-' + field
    forged['expectedIdentity'] = {**forged['expectedIdentity'], **{field: forged[field] for field in (
        'artworkHash', 'placementHash', 'finalUvHash', 'cameraRecipeHash', 'sceneRecipeHash')}}
    platform.lifestyle_store.save_pack(forged)
    forged_response = client.post(
        BASE, headers=A, json={**payload, 'renderPackId': 'forged-ok', 'idempotencyKey': 'forged'},
    )
    assert forged_response.status_code == 409
    assert forged_response.json().get('qaStatus') != 'APPROVED_FOR_ASSET_REVIEW'
    stripped = {
        key: value for key, value in pack.items()
        if key not in ('ok', 'acceptanceFailures', 'aovs', 'productTruthAovPackReady', 'workerEvidence')
    }
    stripped['renderPackId'] = 'stripped'
    platform.lifestyle_store.save_pack(stripped)
    stripped_response = client.post(
        BASE, headers=A, json={**payload, 'renderPackId': 'stripped', 'idempotencyKey': 'stripped'},
    )
    assert stripped_response.status_code == 409
    blanked = {**stripped, 'renderPackId': 'blanked', 'expectedIdentity': {'engineeringHash': stripped['engineeringHash']}}
    platform.lifestyle_store.save_pack(blanked)
    assert client.post(
        BASE, headers=A, json={**payload, 'renderPackId': 'blanked', 'idempotencyKey': 'blanked'},
    ).status_code == 409
    assert calls == []
    malformed = {'tenantId': 'tenant-a', 'renderPackId': 'bad-expected', 'engineeringHash': 'eng',
                 'expectedIdentity': 'eng'}
    platform.lifestyle_store.save_pack(malformed)
    assert client.post(
        BASE, headers=A, json={**payload, 'renderPackId': 'bad-expected', 'idempotencyKey': 'malformed'},
    ).status_code == 409


def test_platform_authority_rejects_self_consistent_artwork_tamper(platform):
    import copy
    import sqlite3

    from fox3d.product_truth import run_phase_841_scenario, validate_product_truth_render_pack

    pack = run_phase_841_scenario(platform, tenant_id='tenant-a')['pack']
    tampered = copy.deepcopy(pack)
    fake = 'f' * 64
    tampered['artworkHash'] = fake
    tampered['expectedIdentity'] = {**tampered['expectedIdentity'], 'artworkHash': fake}
    for row in (tampered.get('aovs') or {}).values():
        if isinstance(row, dict):
            row['artworkHash'] = fake
    worker = tampered.get('workerEvidence')
    if isinstance(worker, dict):
        worker['artworkHash'] = fake
    assert validate_product_truth_render_pack(
        tampered, expected_identity=tampered['expectedIdentity'], plat=platform,
    ) == []
    with sqlite3.connect(platform.lifestyle_store.path) as db:
        db.execute('DELETE FROM packs WHERE tenant=? AND id=?', ('tenant-a', pack['renderPackId']))
    platform.lifestyle_store.save_pack(tampered)
    response = TestClient(create_app(platform)).post(BASE, headers=A, json={
        'renderPackId': tampered['renderPackId'], 'briefId': 'ENTRYWAY', 'idempotencyKey': 'tampered-art'})
    assert response.status_code == 409
    assert response.json().get('qaStatus') != 'APPROVED_FOR_ASSET_REVIEW'
    assert fake not in response.text
    from fox3d.platform import Platform
    restarted = TestClient(create_app(Platform(platform.root)))
    assert restarted.post(BASE, headers=A, json={
        'renderPackId': tampered['renderPackId'], 'briefId': 'ENTRYWAY', 'idempotencyKey': 'restart-tamper',
    }).status_code == 409


def test_rejected_qa_is_preserved(platform, monkeypatch):
    platform.lifestyle_store.save_pack({'tenantId': 'tenant-a', 'renderPackId': 'p',
        'engineeringHash': 'eng', 'expectedIdentity': {'engineeringHash': 'eng'}})
    monkeypatch.setattr('fox3d.generative_gateway.qa_product_consistency',
                        lambda **kwargs: {'decision': 'REJECT_PRODUCT_DRIFT'})
    response = TestClient(create_app(platform)).post(BASE, headers=A, json={
        'renderPackId': 'p', 'briefId': 'CHILD_ROOM', 'idempotencyKey': 'reject'})
    assert response.json()['qaStatus'] == 'REJECT_PRODUCT_DRIFT'


def test_persisted_pack_authority_survives_restart_and_rejects_tampering(platform):
    import sqlite3
    from pathlib import Path

    from fox3d.platform import Platform
    from fox3d.product_truth import run_phase_841_scenario

    # Start the second worker before the first one creates the pack.
    worker = Platform(platform.root)
    pack = run_phase_841_scenario(platform, tenant_id='tenant-a')['pack']
    payload = {'renderPackId': pack['renderPackId'], 'briefId': 'ENTRYWAY', 'idempotencyKey': 'worker'}
    client = TestClient(create_app(worker))
    assert client.post(BASE, headers=B, json=payload).status_code == 404
    response = client.post(BASE, headers=A, json=payload)
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'FIXTURE'
    assert client.post(BASE, headers=A, json=payload).json() == response.json()

    restarted = Platform(platform.root)
    restart_client = TestClient(create_app(restarted))
    response = restart_client.post(BASE, headers=A, json={**payload, 'idempotencyKey': 'restart'})
    assert response.status_code == 200, response.text
    art = platform.artwork.artworks[pack['artworkId']]
    Path(art['path']).write_bytes(b'tampered artwork')
    assert restart_client.post(BASE, headers=A, json={**payload, 'idempotencyKey': 'tampered'}).status_code == 409
    with sqlite3.connect(platform.lifestyle_store.path) as db:
        db.execute('DELETE FROM pack_authority WHERE tenant=? AND id=?', ('tenant-a', pack['renderPackId']))
    assert restart_client.post(BASE, headers=A, json={**payload, 'idempotencyKey': 'missing'}).status_code == 409
