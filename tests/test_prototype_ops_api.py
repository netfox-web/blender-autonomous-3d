"""HTTP coverage for prototype operational records."""
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.platform import Platform
from tests.test_prototype import _eco_change, _ops, _pack_obs
from tests.test_prototype_api import _portfolio_setup


def test_operations_and_tenant_isolation(tmp_path):
    plat = Platform(root=tmp_path / 'live', mock_blender=True)
    ctx = _portfolio_setup(plat)
    client = TestClient(create_app(plat))
    headers = {'X-Tenant-Id': 'pa'}
    other = {'X-Tenant-Id': 'pb'}
    base = {'operatorId': ctx['fixture']['operatorId'], 'shiftId': ctx['shift']['shiftId']}
    create = client.post('/api/prototypes/units', headers=headers, json={**base, 'selectionId': ctx['selection']['selectionId'], 'idempotencyKey': 'unit'})
    uid = create.json()['prototypeUnitId']
    cid = ctx['selection']['candidateId']
    package = client.post(f'/api/prototypes/units/{uid}/evidence-packages', headers=headers, json={**base, 'idempotencyKey': 'package', 'source': 'FIXTURE'})
    assert package.status_code == 200
    package_id = package.json()['evidencePackageId']
    cost_url = f'/api/prototypes/units/{uid}/actual-costs'
    cost = {**base, 'idempotencyKey': 'cost', 'source': 'FIXTURE', 'currency': 'TWD', 'components': {'materialCost': 10}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(cost_url, headers=headers, json=cost), range(2)))
    assert all(r.status_code == 200 for r in responses)
    assert responses[0].json()['costId'] == responses[1].json()['costId']
    assert len(plat.prototype.costs) == 1
    assert responses[0].json()['liveProvider'] is False
    assert client.post(cost_url, headers=headers, json={**cost, 'currency': 'USD'}).status_code == 409
    assert client.post(cost_url, headers=other, json=cost).status_code == 404
    other_operator, other_shift, _, _ = _ops(plat, tenant='pb')
    assert client.post(cost_url, headers=headers, json={**cost, 'operatorId': other_operator['operatorId'], 'shiftId': other_shift['shiftId']}).status_code == 404
    assert client.post(cost_url, headers=headers, json={**cost, 'currency': []}).status_code == 422
    assert client.post(cost_url, headers=headers, json={**cost, 'idempotencyKey': 'stale', 'components': {'engineeringHash': 'stale'}}).status_code != 200
    assert client.post(cost_url, headers=headers, json={**cost, 'remnantReturnId': 'missing'}).status_code == 404
    pack_url = f'/api/prototypes/units/{uid}/packaging-checklists'
    cand = plat.portfolio.candidates[cid]
    observed = _pack_obs(plat, cand, cartonLengthMm=9999)
    pack = {**base, 'idempotencyKey': 'pack', 'source': 'FIXTURE', 'observed': observed}
    with ThreadPoolExecutor(max_workers=2) as pool:
        packs = list(pool.map(lambda _: client.post(pack_url, headers=headers, json=pack), range(2)))
    response = packs[0]
    assert response.status_code == 200 and response.json()['ok'] is False
    assert packs[1].json()['checklistId'] == response.json()['checklistId']
    assert response.json()['certification'] is False
    assert client.post(pack_url, headers=headers, json=pack).json()['checklistId'] == response.json()['checklistId']
    assert len(plat.prototype.checklists) == 1
    assert client.post(pack_url, headers=headers, json={**pack, 'source': 'IMPORTED'}).status_code == 409
    assert client.get(f'/api/prototypes/units/{uid}', headers=headers).json()['state'] == 'HOLD'
    assert client.post(pack_url, headers=other, json=pack).status_code == 404
    missing = _pack_obs(plat, cand)
    del missing['hardwareQty']
    missing_result = client.post(pack_url, headers=headers, json={**pack, 'idempotencyKey': 'missing', 'observed': missing})
    assert missing_result.status_code == 200 and missing_result.json()['ok'] is False
    assert client.get(f'/api/prototypes/units/{uid}', headers=headers).json()['state'] == 'HOLD'
    assert client.post(pack_url, headers=headers, json={**pack, 'idempotencyKey': 'ista', 'observed': {**observed, 'certificationClaim': 'ISTA'}}).status_code != 200
    assert client.post(pack_url, headers=headers, json={**pack, 'idempotencyKey': 'cert', 'observations': {'certification': True}}).status_code != 200
    decision_url = f'/api/prototypes/units/{uid}/decisions'
    decision = {**base, 'idempotencyKey': 'decision', 'decision': 'SCRAP_UNIT', 'reason': 'damaged'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        decisions = list(pool.map(lambda _: client.post(decision_url, headers=headers, json=decision), range(2)))
    assert all(r.status_code == 200 for r in decisions)
    assert decisions[0].json()['decisionId'] == decisions[1].json()['decisionId']
    assert len(plat.prototype.decisions) == 1
    assert client.post(decision_url, headers=headers, json={**decision, 'reason': 'other'}).status_code == 409
    assert client.get(f'/api/prototypes/units/{uid}', headers=headers).json()['state'] == 'SCRAPPED'
    assert client.post(decision_url, headers=other, json=decision).status_code == 404
    assert client.post(decision_url, headers=headers, json={**decision, 'reason': None}).status_code == 422
    eco_url = f'/api/prototypes/candidates/{cid}/ecos'
    eco = {**base, 'idempotencyKey': 'eco', 'reason': 'revision', 'classification': 'ENGINEERING', 'changes': _eco_change(cand)}
    with ThreadPoolExecutor(max_workers=2) as pool:
        ecos = list(pool.map(lambda _: client.post(eco_url, headers=headers, json=eco), range(2)))
    first = ecos[0]
    assert first.status_code == 200, first.text
    assert ecos[1].status_code == 200 and ecos[1].json()['ecoId'] == first.json()['ecoId']
    assert len(plat.prototype.ecos) == 1
    assert client.post(eco_url, headers=headers, json=eco).json()['ecoId'] == first.json()['ecoId']
    assert client.post(eco_url, headers=headers, json={**eco, 'reason': 'different'}).status_code == 409
    assert client.post(eco_url, headers=other, json=eco).status_code == 404
    eid = first.json()['ecoId']
    assert client.get(f'/api/prototypes/ecos/{eid}', headers=headers).status_code == 200
    assert plat.prototype.packages[package_id]['state'] == 'INVALIDATED'
    assert client.get(f'/api/prototypes/ecos/{eid}', headers=other).status_code == 404
    assert client.get('/api/prototypes/ecos', headers=other).json()['total'] == 0


def test_fixture_decision_and_invalid_inputs(tmp_path):
    plat = Platform(root=tmp_path / 'live', mock_blender=True)
    ctx = _portfolio_setup(plat)
    client = TestClient(create_app(plat))
    headers = {'X-Tenant-Id': 'pa'}
    base = {'operatorId': ctx['fixture']['operatorId'], 'shiftId': ctx['shift']['shiftId']}
    uid = client.post('/api/prototypes/units', headers=headers, json={**base, 'selectionId': ctx['selection']['selectionId'], 'idempotencyKey': 'unit'}).json()['prototypeUnitId']
    for op in ('start', 'complete'):
        assert client.post(f'/api/prototypes/units/{uid}/{op}', headers=headers, json={**base, 'idempotencyKey': op}).status_code == 200
    measurement = {**base, 'idempotencyKey': 'measure', 'source': 'FIXTURE', 'values': {'widthMm': 400, 'depthMm': 300, 'heightMm': 800, 'assembledWeightKg': 10, 'assemblyMinutes': 20}}
    assert client.post(f'/api/prototypes/units/{uid}/as-built', headers=headers, json=measurement).status_code == 200
    decision = {**base, 'idempotencyKey': 'pass', 'decision': 'PASS_AS_BUILT', 'reason': 'fixture'}
    url = f'/api/prototypes/units/{uid}/decisions'
    assert client.post(url, headers=headers, json=decision).status_code == 200
    assert client.get(f'/api/prototypes/units/{uid}', headers=headers).json()['physicalPrototypeValidated'] is False
    eco_url = f"/api/prototypes/candidates/{ctx['selection']['candidateId']}/ecos"
    body = {**base, 'idempotencyKey': 'eco', 'reason': 'update', 'classification': 'NON_ENGINEERING_REVISION', 'changes': {}}
    result = client.post(eco_url, headers=headers, json=body)
    assert result.status_code == 200 and result.json()['status'] == 'ACCEPTED_NON_ENGINEERING'
    assert client.post(eco_url, headers=headers, json={**body, 'classification': []}).status_code == 422
    assert client.post(f'/api/prototypes/units/{uid}/actual-costs', headers=headers, json={**base, 'idempotencyKey': 'bad', 'source': 'FIXTURE', 'currency': 'TWD', 'components': {'materialCost': []}}).status_code == 422


def test_eco_recovers_after_portfolio_write(tmp_path, monkeypatch):
    plat = Platform(root=tmp_path / 'live', mock_blender=True)
    ctx = _portfolio_setup(plat)
    client = TestClient(create_app(plat), raise_server_exceptions=False)
    cid = ctx['selection']['candidateId']
    url = f'/api/prototypes/candidates/{cid}/ecos'
    body = {'operatorId': ctx['fixture']['operatorId'], 'shiftId': ctx['shift']['shiftId'], 'idempotencyKey': 'recover', 'reason': 'fit', 'changes': _eco_change(plat.portfolio.candidates[cid])}
    persist = plat.portfolio.persist

    def interrupted():
        persist()
        raise RuntimeError('simulated interruption')

    monkeypatch.setattr(plat.portfolio, 'persist', interrupted)
    assert client.post(url, headers={'X-Tenant-Id': 'pa'}, json=body).status_code == 500
    first_id = plat.portfolio.candidates[cid]['supersededBy']
    monkeypatch.setattr(plat.portfolio, 'persist', persist)
    conflicting = client.post(url, headers={'X-Tenant-Id': 'pa'}, json={**body, 'idempotencyKey': 'different', 'changes': {'width': 999}})
    assert conflicting.status_code == 403
    result = client.post(url, headers={'X-Tenant-Id': 'pa'}, json=body)
    assert result.status_code == 200
    assert result.json()['newCandidateId'] == first_id
    assert len([c for c in plat.portfolio.candidates.values() if c.get('ecoOf') == cid]) == 1


def test_rejected_eco_recovers_after_record_write(tmp_path, monkeypatch):
    plat = Platform(root=tmp_path / 'live', mock_blender=True)
    ctx = _portfolio_setup(plat)
    client = TestClient(create_app(plat), raise_server_exceptions=False)
    cid = ctx['selection']['candidateId']
    url = f'/api/prototypes/candidates/{cid}/ecos'
    body = {'operatorId': ctx['fixture']['operatorId'], 'shiftId': ctx['shift']['shiftId'], 'idempotencyKey': 'reject', 'reason': 'declined', 'accept': False}
    emit = plat.prototype._emit

    def interrupted(event, **kwargs):
        emit(event, **kwargs)
        if event == 'prototype.eco.reject':
            raise RuntimeError('simulated interruption')

    monkeypatch.setattr(plat.prototype, '_emit', interrupted)
    assert client.post(url, headers={'X-Tenant-Id': 'pa'}, json=body).status_code == 500
    monkeypatch.setattr(plat.prototype, '_emit', emit)
    result = client.post(url, headers={'X-Tenant-Id': 'pa'}, json=body)
    assert result.status_code == 200 and result.json()['status'] == 'REJECTED'
    assert len(plat.prototype.ecos) == 1


def test_eco_semantic_recovery_and_superseded_candidate(tmp_path):
    plat = Platform(root=tmp_path / 'live', mock_blender=True)
    ctx = _portfolio_setup(plat)
    client = TestClient(create_app(plat))
    cid = ctx['selection']['candidateId']
    url = f'/api/prototypes/candidates/{cid}/ecos'
    headers = {'X-Tenant-Id': 'pa'}
    body = {'operatorId': ctx['fixture']['operatorId'], 'shiftId': ctx['shift']['shiftId'],
            'idempotencyKey': 'first', 'reason': 'fit', 'changes': _eco_change(plat.portfolio.candidates[cid])}
    first = client.post(url, headers=headers, json=body)
    assert first.status_code == 200
    assert client.post(url, headers=headers, json=body).json()['ecoId'] == first.json()['ecoId']
    # Recovery must also work when the idempotency index is lost.
    plat.prototype.idem.clear()
    retry = client.post(url, headers=headers, json={**body, 'idempotencyKey': 'new-key'})
    assert retry.status_code == 200 and retry.json()['ecoId'] == first.json()['ecoId']
    for changes, classification in [({'width': 999}, 'ENGINEERING'), ({}, 'NON_ENGINEERING_REVISION')]:
        result = client.post(url, headers=headers, json={**body, 'idempotencyKey': classification, 'changes': changes, 'classification': classification})
        assert result.status_code == 403
    assert len(plat.prototype.ecos) == 1


def test_packaging_conflicts_and_all_certification_claims(tmp_path):
    plat = Platform(root=tmp_path / 'live', mock_blender=True)
    ctx = _portfolio_setup(plat)
    client = TestClient(create_app(plat))
    headers = {'X-Tenant-Id': 'pa'}
    base = {'operatorId': ctx['fixture']['operatorId'], 'shiftId': ctx['shift']['shiftId']}
    uid = client.post('/api/prototypes/units', headers=headers, json={**base, 'selectionId': ctx['selection']['selectionId'], 'idempotencyKey': 'unit'}).json()['prototypeUnitId']
    observed = _pack_obs(plat, plat.portfolio.candidates[ctx['selection']['candidateId']])
    url = f'/api/prototypes/units/{uid}/packaging-checklists'
    for field, safe, failure in [('damageDefect', 'NO', 'FAIL'), ('missingParts', 'NO', 'YES'), ('packingFit', 'OK', 'FAIL')]:
        body = {**base, 'idempotencyKey': field, 'source': 'FIXTURE', 'observed': {**observed, field: safe}, 'observations': {field: failure}}
        assert client.post(url, headers=headers, json=body).status_code == 403
        body['idempotencyKey'] += '-failure'
        body['observed'][field] = failure
        result = client.post(url, headers=headers, json=body)
        assert result.status_code == 200 and result.json()['ok'] is False
    stale = {**base, 'idempotencyKey': 'stale-observation', 'source': 'FIXTURE', 'observed': observed, 'observations': {'engineeringHash': 'stale'}}
    assert client.post(url, headers=headers, json=stale).status_code == 403
    for index, (first, second) in enumerate([({'certificationClaim': 'routine', 'testStandard': 'ISTA'}, {}),
                                               ({'certificationClaim': 'routine'}, {'testStandard': 'certified'}),
                                               ({'testStandard': 'routine'}, {'certificationClaim': 'ISTA'})]):
        body = {**base, 'idempotencyKey': f'claim-{index}', 'source': 'FIXTURE', 'observed': {**observed, **first}, 'observations': second}
        assert client.post(url, headers=headers, json=body).status_code == 403
