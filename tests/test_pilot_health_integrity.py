"""Read-only tenant integrity summaries."""
import json
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d import observability, outbox


def test_integrity_is_tenant_scoped_and_get_does_not_mutate(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(observability, "utcnow", lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    evidence = tmp_path / "evidence.json"
    evidence.write_text(json.dumps({"label": "FIXTURE/CHAOS", "chaos": {
        "tenants": ["alpha"], "journalHealthyBeforeTamper": True,
        "journalTamperDetected": True, "tamperDetectionIsolated": True}}))
    monkeypatch.setattr(observability, "CHAOS_EVIDENCE", evidence)
    monkeypatch.setattr(outbox, "utcnow", lambda: datetime(2025, 12, 31, 23, 59, tzinfo=timezone.utc))
    box = platform.pilot.outbox
    box.prepare({"tenantId": "alpha"})
    box.prepare({"tenantId": "beta"})
    before = {p.name: p.read_bytes() for p in box.root.glob('*.json')}
    client = TestClient(create_app(platform))
    a = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'alpha'}).json()
    assert a == client.get('/api/pilot/health', headers={'X-Tenant-Id': 'alpha'}).json()
    assert a['outboxIntegrity'] == {'status': 'BLOCKED_EVIDENCE', 'openCount': 1, 'oldestAgeSeconds': 60.0}
    assert a['journalIntegrity']['status'] == 'BLOCKED_EVIDENCE'
    assert a['isolatedChaosProbe']['status'] == 'FIXTURE'
    b = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'beta'}).json()
    assert b['outboxIntegrity']['openCount'] == 1
    assert b['isolatedChaosProbe'] == {'status': 'UNAVAILABLE'}
    empty = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'empty'}).json()
    assert empty['outboxIntegrity']['openCount'] == 0
    assert empty['outboxIntegrity']['oldestAgeSeconds'] is None
    assert before == {p.name: p.read_bytes() for p in box.root.glob('*.json')}
    assert client.get('/api/pilot/health').status_code == 400
    assert client.post('/api/pilot/health', headers={'X-Tenant-Id': 'alpha'}).status_code == 405


def test_tampered_journal_and_bad_timestamp_fail_closed(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(observability, 'CHAOS_EVIDENCE', tmp_path / 'missing')
    journal = platform.pilot.journal
    journal.append('test', tenant_id='alpha', aggregate_type='test', aggregate_id='1', actor='test')
    journal.tamper('alpha', 0, payload={'changed': True})
    client = TestClient(create_app(platform))
    data = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'alpha'}).json()
    assert data['journalIntegrity']['status'] == 'BLOCKED_EVIDENCE'
    assert data['journalIntegrity']['ok'] is False
    assert client.get('/api/pilot/health', headers={'X-Tenant-Id': 'beta'}).json()['journalIntegrity']['ok'] is True
    tx = platform.pilot.outbox.prepare({'tenantId': 'beta'})
    path = platform.pilot.outbox._path(tx['txId'])
    rec = json.loads(path.read_text())
    rec['at'] = 'bad'
    path.write_text(json.dumps(rec))
    data = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'beta'}).json()
    assert data['outboxIntegrity'] == {'status': 'BLOCKED_EVIDENCE', 'openCount': 1, 'oldestAgeSeconds': None}


def test_corrupted_outbox_tx_status_fails_closed_not_real(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(observability, 'CHAOS_EVIDENCE', tmp_path / 'missing')
    tx = platform.pilot.outbox.prepare({'tenantId': 'alpha'})
    path = platform.pilot.outbox._path(tx['txId'])
    rec = json.loads(path.read_text(encoding='utf-8'))
    rec['status'] = 'CORRUPTED'
    path.write_text(json.dumps(rec), encoding='utf-8')
    assert platform.pilot.outbox.list_open(tenant_id='alpha') == []
    client = TestClient(create_app(platform))
    data = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'alpha'}).json()
    assert data['outboxIntegrity'] == {'status': 'BLOCKED_EVIDENCE', 'openCount': 1, 'oldestAgeSeconds': None}
    assert data['journalIntegrity']['status'] == 'BLOCKED_EVIDENCE'
    assert data['journalIntegrity']['reason'] == 'outbox-corrupt'
    assert client.get('/api/pilot/health', headers={'X-Tenant-Id': 'beta'}).json()['outboxIntegrity']['status'] == 'REAL'


def test_missing_outbox_tenant_id_fails_closed_not_real(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(observability, 'CHAOS_EVIDENCE', tmp_path / 'missing')
    tx = platform.pilot.outbox.prepare({'tenantId': 'alpha'})
    path = platform.pilot.outbox._path(tx['txId'])
    rec = json.loads(path.read_text(encoding='utf-8'))
    rec.pop('tenantId', None)
    path.write_text(json.dumps(rec), encoding='utf-8')
    platform.pilot.outbox._tx_cache.pop(path, None)
    client = TestClient(create_app(platform))
    data = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'alpha'}).json()
    assert data['outboxIntegrity'] == {'status': 'BLOCKED_EVIDENCE', 'openCount': 1, 'oldestAgeSeconds': None}
    assert data['journalIntegrity']['status'] == 'BLOCKED_EVIDENCE'
    assert data['journalIntegrity']['reason'] == 'outbox-corrupt'
    assert platform.pilot.journal.verify('alpha')['status'] != 'REAL'


def test_invalid_json_outbox_tx_fails_closed_not_real(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(observability, 'CHAOS_EVIDENCE', tmp_path / 'missing')
    tx = platform.pilot.outbox.prepare({'tenantId': 'alpha'})
    path = platform.pilot.outbox._path(tx['txId'])
    path.write_text('{broken', encoding='utf-8')
    platform.pilot.outbox._tx_cache.pop(path, None)
    client = TestClient(create_app(platform))
    data = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'alpha'}).json()
    assert data['outboxIntegrity'] == {'status': 'BLOCKED_EVIDENCE', 'openCount': 1, 'oldestAgeSeconds': None}
    assert data['journalIntegrity']['status'] == 'BLOCKED_EVIDENCE'
    assert data['journalIntegrity']['reason'] == 'outbox-corrupt'
    assert platform.pilot.journal.verify('alpha')['status'] != 'REAL'
    assert client.get('/api/pilot/health', headers={'X-Tenant-Id': 'beta'}).json()['outboxIntegrity']['status'] == 'REAL'


def test_array_outbox_tx_status_fails_closed_not_real(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(observability, 'CHAOS_EVIDENCE', tmp_path / 'missing')
    tx = platform.pilot.outbox.prepare({'tenantId': 'alpha'})
    path = platform.pilot.outbox._path(tx['txId'])
    rec = json.loads(path.read_text(encoding='utf-8'))
    rec['status'] = []
    path.write_text(json.dumps(rec), encoding='utf-8')
    platform.pilot.outbox._tx_cache.pop(path, None)
    client = TestClient(create_app(platform))
    data = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'alpha'}).json()
    assert data['outboxIntegrity'] == {'status': 'BLOCKED_EVIDENCE', 'openCount': 1, 'oldestAgeSeconds': None}
    assert data['journalIntegrity']['status'] == 'BLOCKED_EVIDENCE'
    assert data['journalIntegrity']['reason'] == 'outbox-corrupt'
    assert platform.pilot.journal.verify('alpha')['status'] != 'REAL'


def test_tampered_outbox_tx_hash_fails_closed(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(observability, 'CHAOS_EVIDENCE', tmp_path / 'missing')
    tx = platform.pilot.outbox.prepare({'tenantId': 'gamma'})
    path = platform.pilot.outbox._path(tx['txId'])
    rec = json.loads(path.read_text(encoding='utf-8'))
    rec['event'] = {**rec['event'], 'tampered': True}
    path.write_text(json.dumps(rec), encoding='utf-8')
    client = TestClient(create_app(platform))
    data = client.get('/api/pilot/health', headers={'X-Tenant-Id': 'gamma'}).json()
    assert data['outboxIntegrity'] == {'status': 'BLOCKED_EVIDENCE', 'openCount': 1, 'oldestAgeSeconds': None}


def test_chaos_failed_or_malformed_evidence_is_not_success(platform, monkeypatch, tmp_path):
    path = tmp_path / 'evidence.json'
    monkeypatch.setattr(observability, 'CHAOS_EVIDENCE', path)
    client = TestClient(create_app(platform))
    headers = {'X-Tenant-Id': 'alpha'}
    path.write_text(json.dumps({'label': 'FIXTURE/CHAOS', 'chaos': {
        'tenants': ['alpha'], 'journalHealthyBeforeTamper': True,
        'journalTamperDetected': False, 'tamperDetectionIsolated': True}}))
    assert client.get('/api/pilot/health', headers=headers).json()['isolatedChaosProbe']['status'] == 'BLOCKED_EVIDENCE'
    path.write_text('{broken')
    assert client.get('/api/pilot/health', headers=headers).json()['isolatedChaosProbe'] == {'status': 'UNAVAILABLE'}


def test_conflicting_outbox_tenant_blocks_owner_health(platform, monkeypatch, tmp_path):
    monkeypatch.setattr(observability, 'CHAOS_EVIDENCE', tmp_path / 'missing')
    box = platform.pilot.outbox
    tx = box.prepare({'tenantId': 'alpha'})
    path = box._path(tx['txId'])
    rec = json.loads(path.read_text(encoding='utf-8'))
    rec['tenantId'] = 'beta'
    path.write_text(json.dumps(rec), encoding='utf-8')
    client = TestClient(create_app(platform))
    for tenant in ('alpha', 'beta'):
        data = client.get('/api/pilot/health', headers={'X-Tenant-Id': tenant}).json()
        assert data['outboxIntegrity'] == {'status': 'BLOCKED_EVIDENCE', 'openCount': 1, 'oldestAgeSeconds': None}
        assert data['journalIntegrity']['reason'] == 'outbox-corrupt'
    assert client.get('/api/pilot/health', headers={'X-Tenant-Id': 'other'}).json()['outboxIntegrity']['status'] == 'REAL'
