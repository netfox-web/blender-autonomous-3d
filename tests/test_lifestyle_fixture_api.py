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


def test_rejected_qa_is_preserved(platform, monkeypatch):
    platform.lifestyle_store.save_pack({'tenantId': 'tenant-a', 'renderPackId': 'p',
        'engineeringHash': 'eng', 'expectedIdentity': {'engineeringHash': 'eng'}})
    monkeypatch.setattr('fox3d.generative_gateway.qa_product_consistency',
                        lambda **kwargs: {'decision': 'REJECT_PRODUCT_DRIFT'})
    response = TestClient(create_app(platform)).post(BASE, headers=A, json={
        'renderPackId': 'p', 'briefId': 'CHILD_ROOM', 'idempotencyKey': 'reject'})
    assert response.json()['qaStatus'] == 'REJECT_PRODUCT_DRIFT'
