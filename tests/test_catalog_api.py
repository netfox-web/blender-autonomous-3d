"""Catalog isolation, persistence and retry behavior."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.platform import Platform


BASE = '/api/readiness/catalog'
A = {'X-Tenant-Id': 'tenant-a'}
B = {'X-Tenant-Id': 'tenant-b'}


def test_catalog_lifecycle_and_persistence(platform):
    client = TestClient(create_app(platform))
    source = platform.kd.build_sku(tenant_id='tenant-a', kind='DESK_RISER')
    body = {'source': 'kd', 'sourceId': source['productId']}
    assert client.post(BASE + '/skus', headers=B, json=body).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(BASE + '/skus', headers=A, json=body), range(2)))
    assert all(response.status_code == 200 for response in responses)
    sku = responses[0].json()
    assert responses[1].json() == sku
    assert len(client.get(BASE + '/skus', headers=A).json()['items']) == 1
    assert client.post(BASE + '/skus', headers=A, json=body).json() == sku
    sid = sku['skuId']
    assert client.get(BASE + '/skus/' + sid, headers=B).status_code == 404
    assert client.get(BASE + '/skus/' + sid + '/publication', headers=B).status_code == 404
    publication = client.get(BASE + '/skus/' + sid + '/publication', headers=A)
    assert publication.status_code == 200
    assert publication.json()['label'] == 'DRAFT' and publication.json()['liveMachineControl'] is False
    assert 'CERTIFIED' not in publication.text and '上架' not in publication.text
    payload = {'name': 'First', 'skuIds': [sid], 'idempotencyKey': 'one'}
    assert client.post(BASE + '/releases', headers=B, json=payload).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(BASE + '/releases', headers=A, json=payload), range(2)))
    assert all(r.status_code == 200 for r in responses)
    first = responses[0].json()['releaseId']
    assert responses[1].json()['releaseId'] == first
    assert len(client.get(BASE + '/releases', headers=A).json()['items']) == 1
    assert client.post(BASE + '/releases', headers=A, json={**payload, 'name': 'different'}).status_code == 409
    second = client.post(BASE + '/releases', headers=A, json={**payload, 'idempotencyKey': 'two'}).json()['releaseId']
    assert client.post(BASE + '/releases/' + first + '/supersede', headers=B, json={'successor': second}).status_code == 404
    assert client.post(BASE + '/releases/' + first + '/supersede', headers=A, json={'successor': first}).status_code == 409
    assert client.post(BASE + '/releases/' + first + '/supersede', headers=A, json={'successor': 'missing'}).status_code == 404
    assert client.post(BASE + '/releases/' + first + '/supersede', headers=A, json={'successor': second}).json()['stale'] is True
    assert client.post(BASE + '/releases/' + first + '/supersede', headers=A, json={'successor': second}).status_code == 409
    restarted = TestClient(create_app(Platform(platform.root, mock_blender=True)))
    assert restarted.get(BASE + '/skus/' + sid, headers=A).json() == sku
    assert restarted.get(BASE + '/releases/' + first, headers=A).json()['status'] == 'superseded'
    assert restarted.get(BASE + '/releases', headers=B).json()['items'] == []


def test_catalog_validation_and_hash_conflict(platform):
    client = TestClient(create_app(platform))
    for body in ({}, {'source': 'bad', 'sourceId': 'x'}, [], None):
        assert client.post(BASE + '/skus', headers=A, json=body).status_code == 422
    rec = platform.retail_fixtures._store_item('fixture-test', {'fixtureId': 'fixture-test', 'tenantId': 'tenant-a', 'engineeringHash': 'hash-one', 'family': 'fixture'}, tenant_id='tenant-a')
    body = {'source': 'retail', 'sourceId': rec['fixtureId']}
    assert client.post(BASE + '/skus', headers=B, json=body).status_code == 404
    assert client.post(BASE + '/skus', headers=A, json=body).json()['family'] == 'fixture'
    platform.retail_fixtures._store_item('fixture-test', {**rec, 'engineeringHash': 'hash-two'}, tenant_id='tenant-a')
    assert client.post(BASE + '/skus', headers=A, json=body).status_code == 409
    assert client.post(BASE + '/releases', headers=A, json={'name': 'x', 'idempotencyKey': 'x', 'skuIds': []}).status_code == 422


def test_other_sources_and_assembly(platform):
    client = TestClient(create_app(platform))
    for source, factory, id_key in (
        ('acrylic', platform.acrylic, 'productId'),
        ('packaging', platform.packaging, 'packageId'),
    ):
        sid = source + '-item'
        factory._store_item(sid, {id_key: sid, 'tenantId': 'tenant-a', 'engineering': {'engineeringHash': 'hash'},
                                  'instructions': {'steps': ['assemble']}}, tenant_id='tenant-a')
        payload = {'source': source, 'sourceId': sid}
        assert client.post(BASE + '/skus', headers=B, json=payload).status_code == 404
        sku = client.post(BASE + '/skus', headers=A, json=payload).json()
        result = client.get(BASE + '/skus/' + sku['skuId'] + '/publication', headers=A).json()
        assert result['publication']['engineeringHash'] == 'hash'
        assert result['assembly']['label'] == 'PARTIAL'
        assert result['ar']['label'] == 'PARTIAL' and result['web3d']['label'] == 'STUB'


def test_factory_and_portfolio_catalog_sources(platform):
    client = TestClient(create_app(platform))
    run = platform.furniture_factory_run(tenant_id='tenant-a', render=False, text='做一個收納櫃')
    waiting = {'source': 'factory', 'sourceId': run['runId']}
    assert client.post(BASE + '/skus', headers=A, json=waiting).status_code == 404
    assert client.post(BASE + '/skus', headers=B, json=waiting).status_code == 404
    platform.factory.approve(run['runId'], actor='ops')
    sku = client.post(BASE + '/skus', headers=A, json=waiting).json()
    assert sku['engineeringHash'] == run['assembly']['assemblyHash']
    assert sku['source'] == 'factory'
    pub = client.get(BASE + '/skus/' + sku['skuId'] + '/publication', headers=A).json()
    assert pub['web3d']['label'] == 'STUB'
    assert 'CERTIFIED' not in client.get(BASE + '/skus/' + sku['skuId'] + '/publication', headers=A).text

    intent = platform.portfolio.create_intent(tenant_id='tenant-a', segment='STUDENT', demand_source='MOCK', seed='cat1049')
    generated = platform.portfolio.generate_candidates(intent['portfolioId'], tenant_id='tenant-a')
    cand = next(c for c in generated['candidates'] if c['state'] == 'CANDIDATE')
    body = {'source': 'portfolio', 'sourceId': cand['candidateId']}
    assert client.post(BASE + '/skus', headers=B, json=body).status_code == 404
    psku = client.post(BASE + '/skus', headers=A, json=body).json()
    assert psku['engineeringHash'] == cand['engineeringHash']
    platform.portfolio.candidates[cand['candidateId']]['engineeringHash'] = 'mutated-hash'
    platform.portfolio.persist()
    assert client.post(BASE + '/skus', headers=A, json=body).status_code == 409


def test_catalog_factory_and_portfolio_sync_across_platform_instances(platform):
    second = Platform(platform.root, mock_blender=True)
    client_b = TestClient(create_app(second))
    run = platform.furniture_factory_run(tenant_id='tenant-a', render=False, text='跨實例收納櫃')
    waiting = {'source': 'factory', 'sourceId': run['runId']}
    assert client_b.post(BASE + '/skus', headers=A, json=waiting).status_code == 404
    platform.factory.approve(run['runId'], actor='ops')
    sku = client_b.post(BASE + '/skus', headers=A, json=waiting).json()
    assert sku['engineeringHash'] == run['assembly']['assemblyHash']

    intent = platform.portfolio.create_intent(tenant_id='tenant-a', segment='STUDENT', demand_source='MOCK', seed='cat1061-x')
    generated = platform.portfolio.generate_candidates(intent['portfolioId'], tenant_id='tenant-a')
    cand = next(c for c in generated['candidates'] if c['state'] == 'CANDIDATE')
    pbody = {'source': 'portfolio', 'sourceId': cand['candidateId']}
    assert client_b.post(BASE + '/skus', headers=A, json=pbody).json()['engineeringHash'] == cand['engineeringHash']

    third = Platform(platform.root, mock_blender=True)
    third.portfolio.candidates[cand['candidateId']]['engineeringHash'] = 'mutated-in-other-process'
    third.portfolio.persist()
    client_c = TestClient(create_app(Platform(platform.root, mock_blender=True)))
    assert client_c.post(BASE + '/skus', headers=A, json=pbody).status_code == 409


def test_catalog_publication_assembly_steps_manifest_shape(platform):
    client = TestClient(create_app(platform))
    source = platform.kd.build_sku(tenant_id='tenant-a', kind='DESK_RISER')
    instructions = {'version': 2, 'steps': [{'id': 's1', 'title': '鎖緊'}, {'id': 's2', 'title': '裝面板'}], 'manifestHash': 'mh-1'}
    platform.kd.candidates[source['productId']]['instructionsV2'] = instructions
    platform.kd.persist(tenant_id='tenant-a')
    sku = client.post(BASE + '/skus', headers=A, json={'source': 'kd', 'sourceId': source['productId']}).json()
    pub = client.get(BASE + '/skus/' + sku['skuId'] + '/publication', headers=A).json()
    assert isinstance(pub['assembly']['steps'], dict)
    assert pub['assembly']['steps']['steps'][0]['title'] == '鎖緊'


def test_portfolio_catalog_reads_do_not_discard_concurrent_intent(platform, monkeypatch):
    client = TestClient(create_app(platform))
    intent = platform.portfolio.create_intent(tenant_id='tenant-a', seed='existing')
    generated = platform.portfolio.generate_candidates(intent['portfolioId'], tenant_id='tenant-a')
    candidate = generated['candidates'][0]
    body = {'source': 'portfolio', 'sourceId': candidate['candidateId']}
    sku = client.post(BASE + '/skus', headers=A, json=body).json()
    entered, resume = Event(), Event()
    persist = platform.portfolio.persist

    def paused_persist():
        entered.set()
        resume.wait()
        persist()

    monkeypatch.setattr(platform.portfolio, 'persist', paused_persist)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(platform.portfolio.create_intent, tenant_id='tenant-a', seed='concurrent')
        try:
            entered.wait()
            assert client.post(BASE + '/skus', headers=A, json=body).status_code == 200
            assert client.get(BASE + '/skus/' + sku['skuId'] + '/publication', headers=A).status_code == 200
        finally:
            resume.set()
        created = future.result()
    restarted = Platform(platform.root, mock_blender=True)
    assert restarted.portfolio.get_intent(created['portfolioId'], tenant_id='tenant-a') == created
