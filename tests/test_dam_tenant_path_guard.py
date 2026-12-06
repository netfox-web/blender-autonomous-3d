from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.infra import DAM, validate_tenant_id
from fox3d.platform import Platform
from fox3d.twin import ProductDigitalTwin, TwinStore


@pytest.mark.parametrize("tenant", ["../x", "a/b", "a\\b", "..", "x\x00", "", " x", "x ", ".", "system", "a" * 121, "x\x7f"])
def test_invalid_tenant_at_all_storage_boundaries(tmp_path: Path, tenant: str) -> None:
    dam = DAM(tmp_path / "dam")
    with pytest.raises(ValueError):
        dam.put(tenant_id=tenant, kind="test", name="a", data=b"x")
    with pytest.raises(ValueError):
        dam.get("missing", tenant_id=tenant)
    with pytest.raises(ValueError):
        dam.list(tenant_id=tenant)
    store = TwinStore(dam)
    with pytest.raises(ValueError):
        store.create(ProductDigitalTwin(tenantId=tenant, sku="sku"))
    with pytest.raises(ValueError):
        store.get("missing", tenant_id=tenant)
    with pytest.raises(ValueError):
        store.list(tenant_id=tenant)


@pytest.mark.parametrize("tenant", ["sonaqueen-home", "t1", "中文名稱", "a" * 120])
def test_valid_tenant(tmp_path: Path, tenant: str) -> None:
    assert validate_tenant_id(tenant) == tenant
    dam = DAM(tmp_path / "dam")
    obj = dam.put(tenant_id=tenant, kind="test", name="a", data=b"x")
    assert dam.get(obj.asset_id, tenant_id=tenant) == obj
    assert dam.list(tenant_id=tenant) == [obj]


@pytest.mark.parametrize("field", ["kind", "name", "asset_id"])
@pytest.mark.parametrize("value", ["../x", "a/b", "a\\b", "x\x00"])
def test_invalid_path_components(tmp_path: Path, field: str, value: str) -> None:
    dam = DAM(tmp_path / "dam")
    args = {"tenant_id": "t1", "kind": "test", "name": "a", "asset_id": "id", "data": b"x"}
    args[field] = value
    with pytest.raises(ValueError):
        dam.put(**args)  # type: ignore[arg-type]
    if field == "kind":
        with pytest.raises(ValueError):
            dam.list(tenant_id="t1", kind=value)


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    dam = DAM(tmp_path / "dam")
    outside = tmp_path / "outside"
    outside.mkdir()
    (dam.root / "t1").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        dam.put(tenant_id="t1", kind="test", name="a", data=b"x")
    assert not list(outside.iterdir())


@pytest.mark.parametrize("sku", ["ABC/123", "A\\B", "a/b/c"])
def test_twin_store_accepts_sku_with_path_separators(tmp_path: Path, sku: str) -> None:
    dam = DAM(tmp_path / "dam")
    store = TwinStore(dam)
    twin = store.create(ProductDigitalTwin(tenantId="t1", sku=sku), glb_bytes=b"glb")
    assert twin.sku == sku
    obj = dam.get(twin.damAssetId or twin.twinId, tenant_id="t1")
    assert obj.metadata["sku"] == sku
    assert "/" not in Path(obj.path).name.replace("\\", "/")


def test_api_create_twin_rejects_sku_with_slashes_and_upload_encodes(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path / "data", mock_blender=True)
    client = TestClient(create_app(platform), raise_server_exceptions=False)
    headers = {"X-Tenant-Id": "sonaqueen-home"}
    created = client.post("/api/digital-twins", json={"sku": "ABC/123"}, headers=headers)
    assert created.status_code == 422
    uploaded = client.post(
        "/api/digital-twins/upload",
        headers=headers,
        data={"sku": "DEF/456"},
        files={"file": ("a.glb", b"glb")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["twin"]["sku"] == "DEF/456"


def test_api_read_asset_rejects_invalid_tenant_header(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path / "data", mock_blender=True)
    client = TestClient(create_app(platform), raise_server_exceptions=False)
    response = client.get("/api/assets/missing", headers={"X-Tenant-Id": "../x"})
    assert response.status_code == 400


def test_api_read_asset_enforces_tenant_isolation(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path / "data", mock_blender=True)
    asset = platform.dam.put(tenant_id="owner", kind="test", name="asset.png", data=b"private image")
    client = TestClient(create_app(platform))
    url = f"/api/assets/{asset.asset_id}"

    for headers in ({}, {"X-Tenant-Id": ""}, {"X-Tenant-Id": " "}, {"X-Tenant-Id": "../x"}):
        assert client.get(url, headers=headers).status_code == 400
    assert client.get(url, headers={"X-Tenant-Id": "other"}).status_code == 404
    assert client.get("/api/assets/missing", headers={"X-Tenant-Id": "owner"}).status_code == 404
    response = client.get(url, headers={"X-Tenant-Id": "owner"})
    assert response.status_code == 200
    assert response.content == b"private image"
    assert response.headers["content-type"] == "image/png"


def test_api_rejects_escape_and_accepts_upload(tmp_path: Path) -> None:
    platform = Platform(root=tmp_path / "data", mock_blender=True)
    client = TestClient(create_app(platform))
    headers = {"X-Tenant-Id": "../../escape"}
    response = client.post("/api/digital-twins/upload", headers=headers, data={"sku": "sku"}, files={"file": ("a.glb", b"glb")})
    assert response.status_code == 400
    for path, payload in [("/api/render/preview", {"scene": "WHITE_STUDIO"}), ("/api/packaging/structures", {"family": "RSC_CARTON", "render": False})]:
        assert client.post(path, headers=headers, json=payload).status_code == 400
    assert not list(tmp_path.rglob("*escape*"))
    platform.register_node(target_key="mock", name="mock", detected={"blender": True, "cuda": True, "optix": True, "gpuCount": 1, "vramGb": 16, "gpus": [{"gpuIndex": 0, "name": "mock", "vramGb": 16, "freeVramGb": 16}]})
    response = client.post("/api/digital-twins/upload", headers={"X-Tenant-Id": "sonaqueen-home"}, data={"sku": "sku"}, files={"file": ("a.glb", b"glb")})
    assert response.status_code == 200, response.text


def test_shared_root_dam_instances_load_persisted_assets_with_tenant_isolation(tmp_path: Path) -> None:
    dam_root = tmp_path / "dam"
    dam_a = DAM(dam_root)
    dam_b = DAM(dam_root)
    dam_c = DAM(dam_root)

    asset = dam_a.put(tenant_id="owner", kind="traveler", name="wo.html", data=b"traveler-bytes")
    assert asset.asset_id not in dam_b._index
    assert asset.asset_id not in dam_c._index

    with pytest.raises(KeyError):
        dam_c.get(asset.asset_id, tenant_id="other")
    assert asset.asset_id not in dam_c._index

    loaded = dam_b.get(asset.asset_id, tenant_id="owner")
    assert loaded == asset
    assert Path(loaded.path).read_bytes() == b"traveler-bytes"
    with pytest.raises(PermissionError):
        dam_b.get(asset.asset_id, tenant_id="other")


def test_persisted_dam_lookup_rejects_tampered_or_missing_records(tmp_path: Path) -> None:
    from dataclasses import asdict

    data_root = tmp_path / "data"
    writer = Platform(root=data_root, mock_blender=True)
    reader = Platform(root=data_root, mock_blender=True)
    client = TestClient(create_app(reader))

    secret = writer.dam.put(tenant_id="owner", kind="test", name="secret.bin", data=b"secret-payload")
    # Forged store entries under another tenant pointing to owner's file must never be served.
    writer.dam._store.write("other", secret.asset_id, asdict(secret))
    assert client.get(f"/api/assets/{secret.asset_id}", headers={"X-Tenant-Id": "other"}).status_code == 404
    forged = {**asdict(secret), "tenant_id": "other"}
    writer.dam._store.write("other", secret.asset_id, forged)
    assert client.get(f"/api/assets/{secret.asset_id}", headers={"X-Tenant-Id": "other"}).status_code == 404

    # Mismatched asset_id or malformed record schema must return 404, never 500.
    writer.dam._store.write("owner", "wrong-id", asdict(secret))
    assert client.get("/api/assets/wrong-id", headers={"X-Tenant-Id": "owner"}).status_code == 404
    writer.dam._store.write("owner", "malformed-id", {"unexpected": "schema"})
    assert client.get("/api/assets/malformed-id", headers={"X-Tenant-Id": "owner"}).status_code == 404

    # Tampered bytes on disk before reader loads record must be rejected.
    tampered = writer.dam.put(tenant_id="owner", kind="test", name="tampered.bin", data=b"original")
    Path(tampered.path).write_bytes(b"modified")
    assert client.get(f"/api/assets/{tampered.asset_id}", headers={"X-Tenant-Id": "owner"}).status_code == 404

    # Valid asset loads on reader, then returns 404 if the backing file disappears.
    ok = client.get(f"/api/assets/{secret.asset_id}", headers={"X-Tenant-Id": "owner"})
    assert ok.status_code == 200 and ok.content == b"secret-payload"
    Path(secret.path).unlink()
    assert client.get(f"/api/assets/{secret.asset_id}", headers={"X-Tenant-Id": "owner"}).status_code == 404
