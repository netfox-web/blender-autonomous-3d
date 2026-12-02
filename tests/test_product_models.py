import io
from pathlib import Path
import re
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

from fox3d import nas_catalog as nas, product_models as m, recipe_3d as render
from fox3d.product_models_api import product_models_router
from fox3d.ids import sha256_bytes
from fox3d.recipe_workbench import DraftConflict

@pytest.mark.parametrize('fmt',['JPEG','TIFF'])
def test_nas_exif_rational_dpi_import_roundtrip_preserves_original(tmp_path,fmt):
    from fox3d import print_assets
    exif=Image.Exif();exif[282]=IFDRational(300,1);exif[283]=IFDRational(300,1);exif[296]=2
    buf=io.BytesIO();Image.new('RGB',(100,100),'red').save(buf,fmt,exif=exif);raw=buf.getvalue()
    a=print_assets.import_asset(tmp_path,'t',raw,'resolution.'+fmt.lower())
    meta,stored=print_assets.asset(tmp_path,'t',a['id'])
    assert stored==raw and meta['info']['dpi']==[300.,300.]
    assert meta['info']['sizeAuthority']=='REQUIRES_MM_CONFIRMATION'

def cabinet():
    return {'name':'TEST cabinet','family':'cabinet','subtype':'open','geometry':'OPEN_CABINET',
        'widthMm':424.,'depthMm':295.,'heightMm':900.,'panelMm':15.,'backMm':3.,'rows':3,
        'dimensionEvidence':'Synthetic engineering fixture, mm','structureEvidence':'Single column, equal openings, inset back'}

def configured(tmp_path):
    source=tmp_path/'source';(source/'DN0123 cabinet'/'print').mkdir(parents=True)
    buf=io.BytesIO();Image.new('RGB',(100,100),'blue').save(buf,'PNG');raw=buf.getvalue()
    path=source/'DN0123 cabinet'/'print'/'65x45 貼紙.png';path.write_bytes(raw)
    data=tmp_path/'data';render.atomic_json(data/'nas-catalog-config.json',{'sources':[{'id':'wood','family':'cabinet','path':str(source)}]})
    return data,source,path,raw

def test_readonly_inventory_groups_no_inferred_dimensions(tmp_path):
    data,source,path,raw=configured(tmp_path)
    result=nas.scan(data);assert result['fileCount']==1
    snapshot=nas.checked_snapshot(data);g=snapshot['groups'][0]
    assert not g['isVerifiedProduct'] and g['skuCandidates']==['DN0123']
    assert 'widthMm' not in g
    asset=nas.import_file(data,'t',snapshot['files'][0]['id'])
    assert asset['id']==sha256_bytes(raw) and path.read_bytes()==raw
    assert not asset['provenance']['physicalDimensionsVerified']
    nas.scan(data);assert nas.snapshot(data)['files'][0]['id']==snapshot['files'][0]['id']

def test_changed_config_cannot_reuse_source_id(tmp_path):
    data,source,path,raw=configured(tmp_path);nas.scan(data);sid=nas.snapshot(data)['files'][0]['id']
    render.atomic_json(data/'nas-catalog-config.json',{'sources':[]})
    with pytest.raises(ValueError,match='設定已變更'):nas.import_file(data,'t',sid)

def test_failed_scan_preserves_last_complete_snapshot(tmp_path):
    data,source,path,raw=configured(tmp_path);nas.scan(data);before=(data/'nas-catalog-index.json').read_bytes()
    path.unlink();path.parent.rmdir();path.parent.parent.rmdir();source.rmdir()
    with pytest.raises(OSError):nas.scan(data)
    assert (data/'nas-catalog-index.json').read_bytes()==before

def test_source_escape_and_non_artwork_rejected(tmp_path):
    data,source,path,raw=configured(tmp_path);nas.scan(data);s=nas.snapshot(data)
    s['files'][0]['path']='../outside.png';(source.parent/'outside.png').write_bytes(raw)
    render.atomic_json(data/'nas-catalog-index.json',s)
    with pytest.raises(ValueError,match='超出'):nas.import_file(data,'t',s['files'][0]['id'])

@pytest.mark.parametrize('name,expected',[('兩抽床邊櫃','bedside'),('床頭櫃','bedside'),('三層門櫃','hinged'),('三層空櫃','open'),('書櫃','bookcase'),('未知','other')])
def test_wood_subtype(name,expected):assert nas.subtype(name)==expected

def test_drafts_missing_data_tenant_isolation_revision_history(tmp_path):
    a=m.save(tmp_path,'t',{'name':'噴瓶','family':'spray_bottle'},0)
    assert not a['readiness']['previewReady'] and not a['productionReady']
    with pytest.raises(KeyError):m.get(tmp_path,'other',a['id'])
    draft=a['draft'];draft['notes']='Need curved surface and actual dimensions'
    b=m.save(tmp_path,'t',draft,1,a['id']);assert b['revision']==2
    with pytest.raises(DraftConflict):m.save(tmp_path,'t',draft,1,a['id'])
    old=render.read_json(m.directory(tmp_path,'t')/a['id']/'revisions'/'1.json')
    assert old['draft']['notes']==''

@pytest.mark.parametrize('key,value',[('widthMm',float('nan')),('heightMm',float('inf')),('depthMm',0.),('rows',1.5),('panelMm',-3.)])
def test_nonfinite_invalid_geometry_rejected(key,value):
    d=cabinet();d[key]=value
    with pytest.raises(ValueError):m.build_spec(d)

def test_no_generic_box_substituted_for_bottle_or_storage_box():
    for family in ['spray_bottle','mask_box','storage_box_50']:
        with pytest.raises(ValueError):m.Master(name='product',family=family,geometry='RECTANGLE')
    d=cabinet();d['structureEvidence']=' '
    assert not m.readiness(d)['previewReady']

def test_geometry_mm_identity_and_bounds():
    spec=m.build_spec(cabinet());assert len(spec['components'])==7
    for p in spec['components']:
        assert p['size']==[v/1000 for v in p['sizeMm']]
        assert p['location']==[v/1000 for v in p['locationMm']]
        for i,bound in enumerate([424,295,900]):
            lo=p['locationMm'][i]-p['sizeMm'][i]/2;hi=p['locationMm'][i]+p['sizeMm'][i]/2
            assert lo>=(-bound/2 if i<2 else 0)-1e-8
            assert hi<=(bound/2 if i<2 else bound)+1e-8
    d=cabinet();d.update(geometry='HINGED_CABINET',doorMm=15.,gapMm=2.)
    assert len(m.build_spec(d)['components'])==10
    d['widthMm']=25.
    assert not m.readiness(d)['previewReady']

def test_model_identity_changes_for_dimensions_but_not_claims_print_ready(tmp_path):
    d=cabinet();a=m.save(tmp_path,'t',d,0);d['widthMm']=425.;b=m.save(tmp_path,'t',d,1,a['id'])
    assert a['inputHash']!=b['inputHash']
    assert b['readiness']['previewReady'] and not b['readiness']['printReady']
    d['printFaces']=[{'name':'front','widthMm':100.,'heightMm':200.,'evidence':'drawing'}]
    c=m.save(tmp_path,'t',d,2,a['id']);assert not c['readiness']['printReady']


def test_inventory_and_complete_dimensions_do_not_create_finished_templates(tmp_path):
    data,source,path,raw=configured(tmp_path);nas.scan(data)
    assert m.listing(data,'t')['items']==[]
    item=m.save(data,'t',cabinet(),0)
    assert item['readiness']['previewReady']
    assert m.listing(data,'t')['items'][0]['templateState']=='DRAFT'

def test_foreign_artwork_and_duplicate_skus_rejected(tmp_path):
    d=cabinet();d['variants']=[{'sku':'A','artworkAssetId':'a'*64}]
    with pytest.raises((ValueError,KeyError,OSError)):m.save(tmp_path,'t',d,0)
    d['variants']=[{'sku':'A'},{'sku':'A'}]
    with pytest.raises(ValueError):m.save(tmp_path,'t',d,0)

def test_api_missing_tenant_stale_generation_and_mock_gate(tmp_path):
    app=FastAPI();app.include_router(product_models_router(lambda:SimpleNamespace(root=tmp_path,mock_blender=True)))
    c=TestClient(app);h={'X-Tenant-Id':'t'}
    assert c.get('/admin/recipes/models').status_code==200
    assert c.get('/api/product-models').status_code==422
    a=c.post('/api/product-models',headers=h,json={'draft':cabinet(),'expectedRevision':0}).json()
    url='/api/product-models/'+a['id'];payload={'expectedRevision':1,'inputHash':a['inputHash'],'assumptionsAccepted':True}
    assert c.post(url+'/preview',headers=h,json=payload).status_code==503
    payload['expectedRevision']=2;assert c.post(url+'/preview',headers=h,json=payload).status_code==409
    assert c.get(url,headers={'X-Tenant-Id':'other'}).status_code==404
    assert c.get(url+'/files/glb?workspace=t&generation=../../x').status_code==409
    payload.update(expectedRevision=1,assumptionsAccepted=False)
    assert c.post(url+'/preview',headers=h,json=payload).status_code==422


def test_product_models_static_dom_and_dialog_contract():
    static = Path(__file__).resolve().parents[1] / 'src' / 'fox3d' / 'static'
    js = (static / 'product-models.js').read_text(encoding='utf-8')
    html = (static / 'product-models.html').read_text(encoding='utf-8')
    for sink in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
        assert sink not in js, f'product-models.js must not use {sink}'
    html_ids = {match.group(1) for match in re.finditer(r'\bid="([^"]+)"', html)}
    js_ids = {match.group(1) for match in re.finditer(r"""\$\(['"]([a-zA-Z0-9_-]+)['"]\)""", js)}
    missing = sorted(js_ids - html_ids)
    assert not missing, f'product-models.js references missing HTML ids: {missing}'
    for required_id in ('tenant', 'model-confirm-dialog', 'restore-revision-dialog'):
        assert required_id in html_ids
    assert "dialog.returnValue = ''" in js
    assert 'clearTenantScopedUi' in js
    assert 'workspaceBootToken' in js
    assert 'workspaceBooting' in js


def test_cross_tenant_get_and_write_routes_return_404(tmp_path):
    from fox3d import asset_usage, print_assets

    buf = io.BytesIO()
    Image.new('RGB', (64, 64), 'green').save(buf, 'PNG')
    art = print_assets.import_asset(tmp_path, 'tenant-alpha', buf.getvalue(), 'panel.png')
    asset_usage.classify(tmp_path, 'tenant-alpha', art['id'], 'ARTWORK', 'Verified fixture artwork', 0)

    app = FastAPI()
    app.include_router(product_models_router(lambda: SimpleNamespace(root=tmp_path, mock_blender=True)))
    client = TestClient(app)
    alpha = {'X-Tenant-Id': 'tenant-alpha'}
    beta = {'X-Tenant-Id': 'tenant-beta'}

    draft = cabinet()
    draft['variants'] = [{'sku': 'ALPHA-SKU-1', 'artworkAssetId': art['id'], 'note': 'alpha note'}]
    draft['printFaces'] = [{'name': '門片正面', 'widthMm': 380.0, 'heightMm': 270.0, 'bleedMm': 3.0, 'evidence': 'fixture mm'}]
    created = client.post('/api/product-models', headers=alpha, json={'draft': draft, 'expectedRevision': 0})
    assert created.status_code == 201
    mid = created.json()['id']

    cls_res = client.put(f'/api/product-models/{mid}/classification', headers=alpha, json={'categoryId': 'open_3', 'expectedRevision': 0})
    assert cls_res.status_code == 200

    for path in (
        f'/api/product-models/{mid}',
        f'/api/product-models/{mid}/revisions',
        f'/api/product-models/{mid}/revisions/1',
        f'/api/product-models/{mid}/classification',
        f'/api/product-models/{mid}/preview',
        f'/api/product-models/{mid}/composition',
        f'/api/product-models/{mid}/compositions',
    ):
        assert client.get(path, headers=alpha).status_code == 200, path
        assert client.get(path, headers=beta).status_code == 404, path

    assert client.get(f'/api/product-models/{mid}/files/glb', params={'workspace': 'tenant-beta', 'generation': 'a' * 36}).status_code == 404
    assert client.get(f'/api/product-models/{mid}/composition/files/beauty.png', params={'workspace': 'tenant-beta', 'generation': 'a' * 36}).status_code == 404

    assert client.get('/api/product-models', headers=beta).json()['items'] == []
    assert client.get('/api/product-models/assets', headers=beta).json()['items'] == []
    assert client.put(f'/api/product-models/{mid}', headers=beta, json={'draft': cabinet(), 'expectedRevision': 1}).status_code == 404
    assert client.put(f'/api/product-models/{mid}/classification', headers=beta, json={'categoryId': 'open_3', 'expectedRevision': 1}).status_code == 404
    assert client.post(f'/api/product-models/{mid}/revisions/1/restore', headers=beta, json={'expectedRevision': 1}).status_code == 404
    assert client.put(f'/api/product-models/assets/{art["id"]}/usage', headers=beta, json={'role': 'ARTWORK', 'note': 'cross tenant', 'expectedRevision': 1}).status_code == 404


def test_create_idempotency_concurrent_requests_create_once(tmp_path):
    app = FastAPI()
    app.include_router(product_models_router(lambda: SimpleNamespace(root=tmp_path, mock_blender=True)))
    barrier = threading.Barrier(2)
    results = []

    def worker():
        with TestClient(app) as c:
            barrier.wait(timeout=5)
            res = c.post(
                '/api/product-models',
                headers={'X-Tenant-Id': 'tenant-idem'},
                json={'draft': cabinet(), 'expectedRevision': 0, 'idempotencyKey': 'idem-key-1023'},
            )
            results.append((res.status_code, res.json()['id']))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert len(results) == 2
    assert all(code == 201 for code, _ in results)
    assert results[0][1] == results[1][1]
    assert m.listing(tmp_path, 'tenant-idem')['total'] == 1


def test_hostile_strings_roundtrip_as_data_without_claiming_release(tmp_path):
    hostile = '"><img src=x onerror=alert(1)>'
    d = cabinet()
    d['name'] = hostile
    d['variants'] = [{'sku': hostile, 'artworkAssetId': '', 'note': hostile}]
    d['printFaces'] = [{'name': hostile, 'widthMm': 200.0, 'heightMm': 150.0, 'bleedMm': 2.0, 'evidence': hostile, 'originNote': hostile}]
    saved = m.save(tmp_path, 'tenant-xss', d, 0)
    assert saved['draft']['name'] == hostile
    assert saved['draft']['variants'][0]['sku'] == hostile
    assert saved['draft']['printFaces'][0]['name'] == hostile
    assert saved['productionReady'] is False
    assert saved['readiness']['previewReady'] is True
    assert saved['readiness']['printReady'] is False
    assert saved['readiness']['physicalDimensionsVerified'] is False
