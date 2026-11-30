"""KD production API tenant, validation and costing regressions."""
from fastapi.testclient import TestClient

from fox3d.api import create_app


def test_batch_lifecycle_and_validation(platform):
    client = TestClient(create_app(platform))
    a, b = {"X-Tenant-Id": "tenant-a"}, {"X-Tenant-Id": "tenant-b"}
    rec = platform.kd.build_sku(tenant_id="tenant-a", kind="DESK_RISER")
    cid = rec["productId"]
    payload = {"items": [{"skuId": cid, "qty": 1}], "idempotencyKey": "batch-one"}
    first = client.post('/api/kd/production-batches', headers=a, json=payload)
    assert first.status_code == 200
    batch = first.json()
    assert batch['erp'] is False and batch['liveMachineControl'] is False
    assert client.post('/api/kd/production-batches', headers=a, json=payload).json()['batchId'] == batch['batchId']
    assert client.get('/api/kd/production-batches', headers=a).json()['total'] == 1
    assert client.get('/api/kd/production-batches/' + batch['batchId'], headers=a).json()['aggregateBom']
    assert client.get('/api/kd/production-batches', headers=b).json()['total'] == 0
    assert client.get('/api/kd/production-batches/' + batch['batchId'], headers=b).status_code == 404
    assert client.post('/api/kd/production-batches', headers=b, json=payload).status_code == 404
    assert client.get(f'/api/kd/candidates/{cid}/quantity-breaks?q=1', headers=b).status_code == 404
    assert client.post(f'/api/kd/candidates/{cid}/ecommerce-assets', headers=b, json={}).status_code == 404
    for bad in ({'items': [], 'idempotencyKey': 'x'}, {'items': [{'skuId': cid, 'qty': -1}], 'idempotencyKey': 'x'}, [], None):
        response = client.post('/api/kd/production-batches', headers=a, json=bad)
        assert response.status_code == 422
        assert 'Traceback' not in response.text


def test_breaks_and_capacity_and_missing_spec_tenant(platform):
    client = TestClient(create_app(platform))
    h = {'X-Tenant-Id': 'tenant-a'}
    rec = platform.kd.build_sku(tenant_id='tenant-a', kind='DESK_RISER')
    cid = rec['productId']
    rows = client.get(f'/api/kd/candidates/{cid}/quantity-breaks?q=1,50', headers=h).json()['items']
    non_material = sum(rec['landed'][k] for k in ('hardwareCost', 'processingCost', 'packagingCost', 'logisticsCost', 'assemblyCost'))
    assert rows[1]['unitLandedCost'] >= non_material
    assert rows[0]['grossMargin'] != rows[1]['grossMargin']
    assert all(row['source'] == 'ESTIMATED' for row in rows)
    for q in ('0', '501', '1,2,3,4,5,6,7', '1.5'):
        assert client.get(f'/api/kd/candidates/{cid}/quantity-breaks', headers=h, params={'q': q}).status_code == 422
    platform.kd.max_unapproved_per_tenant = 1
    assert client.post('/api/kd/reverse-rd', headers=h, json={}).status_code == 409
    assert client.post('/api/kd/optimized-board', headers=h, json={'count': 1}).status_code == 409
    platform.parametrics[cid]['spec'] = dict(platform.parametrics[cid]['spec'])
    platform.parametrics[cid]['spec'].pop('tenantId')
    assert client.post(f'/api/kd/candidates/{cid}/ecommerce-assets', headers=h, json={}).status_code == 404


def test_concurrent_batch_retry_and_conflict(platform):
    from concurrent.futures import ThreadPoolExecutor

    client = TestClient(create_app(platform))
    h = {'X-Tenant-Id': 'tenant-a'}
    cid = platform.kd.build_sku(tenant_id='tenant-a', kind='DESK_RISER')['productId']
    body = {'items': [{'skuId': cid, 'qty': 1}], 'idempotencyKey': 'same'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post('/api/kd/production-batches', headers=h, json=body), range(2)))
    assert all(response.status_code == 200 for response in responses)
    assert len({response.json()['batchId'] for response in responses}) == 1
    assert client.get('/api/kd/production-batches', headers=h).json()['total'] == 1
    body['items'][0]['qty'] = 2
    assert client.post('/api/kd/production-batches', headers=h, json=body).status_code == 409


def test_generation_labels_and_count_validation(platform):
    client = TestClient(create_app(platform))
    h = {'X-Tenant-Id': 'tenant-a'}
    result = client.post('/api/kd/reverse-rd', headers=h, json={})
    assert result.status_code == 200
    assert result.json()['demand'] == 'MOCK' and result.json()['market'] == 'MARKET_UNVERIFIED'
    result = client.post('/api/kd/optimized-board', headers=h, json={'count': 1})
    assert result.status_code == 200
    assert result.json()['demand'] == 'MOCK' and result.json()['market'] == 'MARKET_UNVERIFIED'
    for count in (0, 11, True, 1.5):
        assert client.post('/api/kd/optimized-board', headers=h, json={'count': count}).status_code == 422


def test_mock_assets_are_labelled(platform):
    client = TestClient(create_app(platform))
    h = {'X-Tenant-Id': 'tenant-a'}
    cid = platform.kd.build_sku(tenant_id='tenant-a', kind='DESK_RISER')['productId']
    response = client.post(f'/api/kd/candidates/{cid}/ecommerce-assets', headers=h, json={})
    assert response.status_code == 200
    assert response.json()['renderLabel'] == 'MOCK'
    assert response.json()['ar']['label'] == 'PARTIAL'


def test_batch_quantity_boundaries(platform):
    client = TestClient(create_app(platform))
    h = {'X-Tenant-Id': 'tenant-a'}
    cid = platform.kd.build_sku(tenant_id='tenant-a', kind='DESK_RISER')['productId']
    for qty in (0, 501, True, 1.5, '2', None):
        response = client.post('/api/kd/production-batches', headers=h, json={
            'items': [{'skuId': cid, 'qty': qty}], 'idempotencyKey': 'invalid',
        })
        assert response.status_code == 422
        assert 'Traceback' not in response.text
    response = client.post('/api/kd/production-batches', headers=h, json={
        'items': [{'skuId': cid, 'qty': 300}, {'skuId': cid, 'qty': 201}], 'idempotencyKey': 'too-many',
    })
    assert response.status_code == 422
