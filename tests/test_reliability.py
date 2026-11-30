"""Phase 361–420 reliability. MOCK/unit/FIXTURE — not Production Ready."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import pytest
from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.inventory import MaterialLotRegistry, StockShortage
from fox3d.mfg_release import product_snapshot
from fox3d.qc import FAMILY_TOLERANCES, plan_hash
from fox3d.workorder import FIXTURE_AUTO_SEED, STRICT_STOCK


def test_partial_shortage_rolls_back_and_is_repeatable(platform):
    a = platform.pilot.receiving.import_receipt(
        {"supplierLot": "A2", "material": "PB_18_WHITE", "thickness": 18, "quantity": 2},
        tenant_id="ps",
        actor="recv",
        source="MANUAL",
        idempotency_key="A2",
    )
    b = platform.pilot.receiving.import_receipt(
        {"supplierLot": "B1", "material": "PB_18_WHITE", "thickness": 18, "quantity": 1},
        tenant_id="ps",
        actor="recv",
        source="MANUAL",
        idempotency_key="B1",
    )
    wo, _rel, wo_svc = _wo(platform, tenant="ps")
    wo["quantity"] = 5
    wo_svc.release_for_execution(wo["workOrderId"], actor="ops")
    before = {
        "a": wo_svc.lots.quantities(a["lotId"], tenant_id="ps"),
        "b": wo_svc.lots.quantities(b["lotId"], tenant_id="ps"),
    }
    for _ in range(10):
        with pytest.raises(StockShortage):
            wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="ps", allocation_policy=STRICT_STOCK)
        assert wo_svc.lots.quantities(a["lotId"], tenant_id="ps") == before["a"]
        assert wo_svc.lots.quantities(b["lotId"], tenant_id="ps") == before["b"]
    restarted = __import__("fox3d.inventory", fromlist=["MaterialLotRegistry"]).MaterialLotRegistry(platform.lots.root)
    assert restarted.quantities(a["lotId"], tenant_id="ps") == before["a"]
    wins = []

    def _go(i: int) -> None:
        try:
            wo_svc.lots.allocate_requirement(tenant_id="ps", work_order_id=f"c{i}", quantity=5, material="PB_18_WHITE", thickness=18)
            wins.append(i)
        except StockShortage:
            pass

    from concurrent.futures import ThreadPoolExecutor, as_completed as _ac

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(_ac([pool.submit(_go, i) for i in range(8)]))
    assert wins == []
    assert wo_svc.lots.quantities(a["lotId"], tenant_id="ps") == before["a"]


def test_material_and_thickness_compatibility(platform):
    oak = platform.pilot.receiving.import_receipt(
        {"supplierLot": "OAK", "material": "OAK", "thickness": 18, "quantity": 6},
        tenant_id="mat",
        actor="recv",
        source="MANUAL",
        idempotency_key="OAK",
    )
    thin = platform.pilot.receiving.import_receipt(
        {"supplierLot": "THIN", "material": "PB_18_WHITE", "thickness": 12, "quantity": 6},
        tenant_id="mat",
        actor="recv",
        source="MANUAL",
        idempotency_key="THIN",
    )
    wo, rel, wo_svc = _wo(platform, tenant="mat")
    wo_svc.release_for_execution(wo["workOrderId"], actor="ops")
    oak_before = wo_svc.lots.quantities(oak["lotId"], tenant_id="mat")
    thin_before = wo_svc.lots.quantities(thin["lotId"], tenant_id="mat")
    with pytest.raises(StockShortage):
        wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="mat", allocation_policy=STRICT_STOCK)
    assert wo_svc.lots.quantities(oak["lotId"], tenant_id="mat") == oak_before
    assert wo_svc.lots.quantities(thin["lotId"], tenant_id="mat") == thin_before
    qrec = platform.pilot.receiving.import_receipt(
        {"supplierLot": "QPB", "material": "PB_18_WHITE", "thickness": 18, "quantity": 4, "expectedMaterial": "MDF"},
        tenant_id="mat",
        actor="recv",
        source="IMPORTED",
        idempotency_key="QPB",
    )
    assert qrec["quarantined"] is True
    with pytest.raises(StockShortage):
        wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="mat", allocation_policy=STRICT_STOCK)
    good1 = platform.pilot.receiving.import_receipt(
        {"supplierLot": "G1", "material": "PB_18_WHITE", "thickness": 18, "quantity": 1},
        tenant_id="mat",
        actor="recv",
        source="MANUAL",
        idempotency_key="G1",
    )
    good2 = platform.pilot.receiving.import_receipt(
        {"supplierLot": "G2", "material": "PB_18_WHITE", "thickness": 18, "quantity": 10},
        tenant_id="mat",
        actor="recv",
        source="MANUAL",
        idempotency_key="G2",
    )
    reserved = wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="mat", allocation_policy=STRICT_STOCK)
    assert reserved["materialReserved"] is True
    tot = wo_svc.lots.quantities(good1["lotId"], tenant_id="mat")["reserved"] + wo_svc.lots.quantities(good2["lotId"], tenant_id="mat")["reserved"]
    assert tot >= 1
    assert wo_svc.lots.conservation_ok(tenant_id="mat")["ok"] is True
    _ = rel


def test_tenant_scoped_receipt_and_console(platform):
    a = platform.pilot.receiving.import_receipt(
        {"supplierLot": "K", "material": "PB_18_WHITE", "quantity": 1, "thickness": 18},
        tenant_id="ta",
        actor="a",
        source="IMPORTED",
        idempotency_key="same-key",
    )
    b = platform.pilot.receiving.import_receipt(
        {"supplierLot": "K", "material": "PB_18_WHITE", "quantity": 1, "thickness": 18},
        tenant_id="tb",
        actor="b",
        source="IMPORTED",
        idempotency_key="same-key",
    )
    assert a["receiptId"] != b["receiptId"]
    client = TestClient(create_app(platform))
    denied = client.post(
        "/api/pilot/receipts",
        json={"tenantId": "tb", "material": "PB_18_WHITE", "quantity": 1, "supplierLot": "X"},
        headers={"X-Tenant-Id": "ta"},
    )
    assert denied.status_code == 403
    ca = platform.pilot.logistics.instantiate_cartons(
        tenant_id="ta", work_order_id="wa", batch_id="ba", plan={"length": 1, "width": 1, "height": 1}, quantity=1
    )
    cb = platform.pilot.logistics.instantiate_cartons(
        tenant_id="tb", work_order_id="wb", batch_id="bb", plan={"length": 1, "width": 1, "height": 1}, quantity=1
    )
    with pytest.raises(PermissionError):
        platform.pilot.logistics.shipment_draft(origin="TW", destination="X", carton_ids=[ca[0]["cartonId"], cb[0]["cartonId"]])
    sa = platform.pilot.logistics.shipment_draft(origin="TW", destination="A", carton_ids=[ca[0]["cartonId"]])
    cons_a = platform.pilot.console(tenant_id="ta")
    cons_b = platform.pilot.console(tenant_id="tb")
    assert sa["shipmentId"] in {s["shipmentId"] for s in cons_a["shipments"]}
    assert sa["shipmentId"] not in {s["shipmentId"] for s in cons_b["shipments"]}
    assert all(s.get("tenantId") == "ta" for s in cons_a["shipments"])


def test_sheet_dimensions_and_grain_enforced(platform):
    small = platform.pilot.receiving.import_receipt(
        {"supplierLot": "SM", "material": "PB_18_WHITE", "thickness": 18, "quantity": 4, "length": 2000, "width": 1000, "grain": "length"},
        tenant_id="dim",
        actor="recv",
        source="MANUAL",
        idempotency_key="SM",
    )
    wrong_grain = platform.pilot.receiving.import_receipt(
        {"supplierLot": "WG", "material": "PB_18_WHITE", "thickness": 18, "quantity": 4, "length": 2440, "width": 1220, "grain": "width"},
        tenant_id="dim",
        actor="recv",
        source="MANUAL",
        idempotency_key="WG",
    )
    no_grain = platform.lots.create(tenant_id="dim", material="PB_18_WHITE", thickness=18, sheet_count=4, length=2440, width=1220, grain="any")
    wo, rel, wo_svc = _wo(platform, tenant="dim")
    wo_svc.release_for_execution(wo["workOrderId"], actor="ops")
    small_before = wo_svc.lots.quantities(small["lotId"], tenant_id="dim")
    grain_before = wo_svc.lots.quantities(wrong_grain["lotId"], tenant_id="dim")
    none_before = wo_svc.lots.quantities(no_grain["lotId"], tenant_id="dim")
    with pytest.raises(StockShortage):
        wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="dim", allocation_policy=STRICT_STOCK)
    assert wo_svc.lots.quantities(small["lotId"], tenant_id="dim") == small_before
    assert wo_svc.lots.quantities(wrong_grain["lotId"], tenant_id="dim") == grain_before
    assert wo_svc.lots.quantities(no_grain["lotId"], tenant_id="dim") == none_before
    good = platform.pilot.receiving.import_receipt(
        {"supplierLot": "OK", "material": "PB_18_WHITE", "thickness": 18, "quantity": 6, "length": 2440, "width": 1220, "grain": "length"},
        tenant_id="dim",
        actor="recv",
        source="MANUAL",
        idempotency_key="OK",
    )
    reserved = wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="dim", allocation_policy=STRICT_STOCK)
    assert reserved["materialReserved"] is True
    assert wo_svc.lots.quantities(good["lotId"], tenant_id="dim")["reserved"] >= 1
    _ = rel


def test_receipt_geometry_roundtrip_and_expected_mismatch(platform):
    rec = platform.pilot.receiving.import_receipt(
        {"supplierLot": "GEO", "material": "PB_18_WHITE", "thickness": 18, "quantity": 2, "length": 2100, "width": 1100, "grain": "width"},
        tenant_id="geo",
        actor="ops",
        source="IMPORTED",
        idempotency_key="GEO",
    )
    lot = platform.lots.get(rec["lotId"], tenant_id="geo")
    assert lot["length"] == 2100
    assert lot["width"] == 1100
    assert lot["grain"] == "width"
    bad = platform.pilot.receiving.import_receipt(
        {
            "supplierLot": "GEO2",
            "material": "PB_18_WHITE",
            "thickness": 18,
            "quantity": 2,
            "length": 2000,
            "width": 1000,
            "grain": "length",
            "expectedLength": 2440,
            "expectedWidth": 1220,
            "expectedGrain": "length",
        },
        tenant_id="geo",
        actor="ops",
        source="IMPORTED",
        idempotency_key="GEO2",
    )
    assert bad["quarantined"] is True
    with pytest.raises(PermissionError):
        platform.lots.reserve_sheets(bad["lotId"], tenant_id="geo", work_order_id="x", quantity=1)


def test_tenant_scoped_wo_release_carton_idempotency(platform):
    product_a = platform.kd.build_sku(tenant_id="ia", kind="OPEN_SHELF")
    product_b = platform.kd.build_sku(tenant_id="ib", kind="OPEN_SHELF")
    rel_a = platform.pilot.open_release(product_a, tenant_id="ia", family="KD_FURNITURE")
    rel_b = platform.pilot.open_release(product_b, tenant_id="ib", family="KD_FURNITURE")
    wo_a = platform.pilot.workorders.create(tenant_id="ia", release=rel_a, quantity=1, actor="ops", idempotency_key="same-key")
    wo_b = platform.pilot.workorders.create(tenant_id="ib", release=rel_b, quantity=1, actor="ops", idempotency_key="same-key")
    assert wo_a["workOrderId"] != wo_b["workOrderId"]
    again = platform.pilot.workorders.create(tenant_id="ia", release=rel_a, quantity=1, actor="ops", idempotency_key="same-key")
    assert again["workOrderId"] == wo_a["workOrderId"]
    snap = product_snapshot(platform.kd.build_sku(tenant_id="ia", kind="DESK_RISER"), family="KD_FURNITURE")
    r1 = platform.pilot.releases.create(snap, tenant_id="ia", created_by="eng", idempotency_key="same-key")
    r2 = platform.pilot.releases.create(snap, tenant_id="ib", created_by="eng", idempotency_key="same-key")
    assert r1["releaseId"] != r2["releaseId"]
    r1b = platform.pilot.releases.create(snap, tenant_id="ia", created_by="eng", idempotency_key="same-key")
    assert r1b["releaseId"] == r1["releaseId"]
    c_a = platform.pilot.logistics.instantiate_cartons(
        tenant_id="ia", work_order_id="wa", batch_id="ba", plan={"length": 1, "width": 1, "height": 1}, quantity=1, idempotency_key="same-key"
    )
    c_b = platform.pilot.logistics.instantiate_cartons(
        tenant_id="ib", work_order_id="wb", batch_id="bb", plan={"length": 1, "width": 1, "height": 1}, quantity=1, idempotency_key="same-key"
    )
    assert c_a[0]["cartonId"] != c_b[0]["cartonId"]
    c_a2 = platform.pilot.logistics.instantiate_cartons(
        tenant_id="ia", work_order_id="wa", batch_id="ba", plan={"length": 1, "width": 1, "height": 1}, quantity=1, idempotency_key="same-key"
    )
    assert c_a2[0]["cartonId"] == c_a[0]["cartonId"]
    ship = platform.pilot.logistics.shipment_draft(origin="TW", destination="A", carton_ids=[c_a[0]["cartonId"]])
    collide = platform.pilot.logistics.instantiate_cartons(
        tenant_id="ia",
        work_order_id="wx",
        batch_id="bx",
        plan={"length": 1, "width": 1, "height": 1},
        quantity=1,
        idempotency_key=f"TW:A:{c_a[0]['cartonId']}:ground",
    )
    assert collide[0]["cartonId"] != ship["shipmentId"]
    cons_a = platform.pilot.console(tenant_id="ia")
    cons_b = platform.pilot.console(tenant_id="ib")
    assert wo_a["workOrderId"] in {w["workOrderId"] for w in cons_a["workOrders"]}
    assert wo_a["workOrderId"] not in {w["workOrderId"] for w in cons_b["workOrders"]}


def test_strict_stock_no_phantom_lot(platform):
    wo, rel, wo_svc = _wo(platform, tenant="strict")
    wo_svc.release_for_execution(wo["workOrderId"], actor="ops")
    with pytest.raises(StockShortage) as exc:
        wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="strict", allocation_policy=STRICT_STOCK)
    assert exc.value.payload["code"] == "SHORTAGE"
    assert not wo_svc.lots.list(tenant_id="strict")
    pr = platform.pilot.receiving.draft_purchase_request(
        tenant_id="strict", material="PB_18_WHITE", quantity=2, actor="ops", shortage=exc.value.payload
    )
    assert pr["sent"] is False and pr["payment"] is False
    assert pr["status"] == "WAITING_HUMAN_APPROVAL"


def test_fixture_auto_seed_labeled(platform):
    wo, _rel, wo_svc = _wo(platform, tenant="fix")
    wo_svc.release_for_execution(wo["workOrderId"], actor="ops")
    reserved = wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="fix", allocation_policy=FIXTURE_AUTO_SEED)
    assert reserved["allocationPolicy"] == FIXTURE_AUTO_SEED
    assert reserved["truthLabel"] == "FIXTURE"
    assert any(i.get("truthLabel") == "FIXTURE" for i in reserved["reservations"] if i.get("kind") == "lot")


def test_concurrent_reserve_no_oversell(tmp_path):
    lots = MaterialLotRegistry(tmp_path / "lots")
    lot = lots.create(tenant_id="t", material="PB_18_WHITE", thickness=18, sheet_count=1)
    wins = []

    def _go(i: int) -> None:
        try:
            lots.reserve_sheets(lot["lotId"], tenant_id="t", work_order_id=f"w{i}", quantity=1)
            wins.append(i)
        except (StockShortage, PermissionError):
            pass

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(as_completed([pool.submit(_go, i) for i in range(40)]))
    assert len(wins) == 1
    q = lots.quantities(lot["lotId"], tenant_id="t")
    assert q["available"] == 0 and q["reserved"] == 1 and q["consumed"] == 0 and q["conserved"]


def test_lot_restart_and_idempotent_reserve(tmp_path):
    root = tmp_path / "lots"
    lots = MaterialLotRegistry(root)
    lot = lots.create(tenant_id="t", material="PB_18_WHITE", thickness=18, sheet_count=5)
    first = lots.reserve_sheets(lot["lotId"], tenant_id="t", work_order_id="wo1", quantity=2)
    again = lots.reserve_sheets(lot["lotId"], tenant_id="t", work_order_id="wo1", quantity=2)
    assert again["reservationId"] == first["reservationId"]
    q = lots.quantities(lot["lotId"], tenant_id="t")
    assert q["available"] == 3 and q["reserved"] == 2
    lots2 = MaterialLotRegistry(root)
    q2 = lots2.quantities(lot["lotId"], tenant_id="t")
    assert q2 == q
    item = (lots2.get(lot["lotId"], tenant_id="t")["reservations"] or {})[first["reservationId"]]
    assert item["workOrderId"] == "wo1" and item["state"] == "RESERVED"


def test_partial_consume_then_cancel(platform):
    rec = platform.pilot.receiving.import_receipt(
        {"supplierLot": "P1", "material": "PB_18_WHITE", "quantity": 6, "thickness": 18},
        tenant_id="part",
        actor="recv",
        source="MANUAL",
        idempotency_key="part:P1",
    )
    wo, _rel, wo_svc = _wo(platform, tenant="part")
    wo_svc.release_for_execution(wo["workOrderId"], actor="ops")
    reserved = wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="part", allocation_policy=STRICT_STOCK)
    lot_items = [i for i in reserved["reservations"] if i.get("kind") == "lot"]
    wo_svc.consume_one(wo["workOrderId"], lot_items[0]["reservationId"], actor="ops")
    before = wo_svc.lots.quantities(rec["lotId"], tenant_id="part")
    wo_svc.cancel(wo["workOrderId"], actor="ops")
    after = wo_svc.lots.quantities(rec["lotId"], tenant_id="part")
    assert after["consumed"] == before["consumed"]
    assert after["reserved"] == 0
    assert after["conserved"] is True


def test_workorder_illegal_transitions(platform):
    wo, rel, wo_svc = _wo(platform, tenant="sm")
    with pytest.raises(PermissionError):
        wo_svc.start_operation(wo["workOrderId"], "panel_cutting", actor="ops")
    wo_svc.release_for_execution(wo["workOrderId"], actor="ops")
    with pytest.raises(PermissionError):
        wo_svc.start_operation(wo["workOrderId"], "panel_cutting", actor="ops")
    platform.pilot.receiving.import_receipt(
        {"supplierLot": "SM", "material": "PB_18_WHITE", "quantity": 8, "thickness": 18},
        tenant_id="sm",
        actor="recv",
        source="MANUAL",
        idempotency_key="sm:SM",
    )
    wo_svc.reserve_materials(wo["workOrderId"], actor="ops", tenant_id="sm", allocation_policy=STRICT_STOCK)
    op = wo_svc.start_operation(wo["workOrderId"], "panel_cutting", actor="ops")
    with pytest.raises(PermissionError):
        wo_svc.complete(wo["workOrderId"], actor="ops")
    wo_svc.complete_operation(wo["workOrderId"], op["opId"], actor="ops")
    for step in wo_svc.get(wo["workOrderId"])["traveler"]["steps"][1:]:
        o = wo_svc.start_operation(wo["workOrderId"], step["operation"], actor="ops")
        wo_svc.complete_operation(wo["workOrderId"], o["opId"], actor="ops")
    with pytest.raises(PermissionError):
        wo_svc.complete(wo["workOrderId"], actor="ops")
    mutated = dict(rel["snapshot"])
    mutated["engineeringHash"] = "ff" * 32
    platform.pilot.releases.refresh_stale(rel["releaseId"], mutated)
    with pytest.raises(PermissionError):
        wo_svc.create(tenant_id="sm", release=platform.pilot.releases.get(rel["releaseId"]), quantity=1, actor="ops", batch_id="stale")
    done = wo_svc.get(wo["workOrderId"])
    for spec in platform.pilot.qc.schema(done["productFamily"]):
        nominal = float(spec["nominal"] if spec["nominal"] is not None else 100)
        platform.pilot.qc.record(
            tenant_id="sm",
            work_order_id=wo["workOrderId"],
            stage="FINAL" if spec.get("requiredFinal") else "IN_PROCESS",
            check_id=spec["checkId"],
            measured=nominal,
            nominal=nominal,
            tol=float(spec["tol"]),
            unit=spec["unit"],
            operator="ops",
            required_final=bool(spec.get("requiredFinal")),
            source="TEST_DATA",
        )
    cartons = platform.pilot.logistics.instantiate_cartons(
        tenant_id="sm",
        work_order_id=wo["workOrderId"],
        batch_id=done["batchId"],
        plan={"length": 1, "width": 1, "height": 1},
        quantity=1,
        contents=[{"sku": "product", "qty": 1}],
    )
    wo_svc.set_packing(wo["workOrderId"], [c["cartonId"] for c in cartons])
    wo_svc.complete(wo["workOrderId"], actor="ops")
    with pytest.raises(PermissionError):
        wo_svc.cancel(wo["workOrderId"], actor="ops")
    with pytest.raises(PermissionError):
        wo_svc._require(wo["workOrderId"], tenant_id="other")


def test_qc_plan_pinned_against_schema_change(platform):
    wo, rel, wo_svc = _wo(platform, tenant="pin")
    pinned = wo["qcPlanHash"]
    assert pinned == rel.get("qcPlanHash") or pinned == plan_hash(wo["qcPlan"])
    original = list(FAMILY_TOLERANCES["KD_FURNITURE"])
    FAMILY_TOLERANCES["KD_FURNITURE"] = original + [{"checkId": "NEW_CHECK", "nominal": 1.0, "tol": 0, "unit": "x", "requiredFinal": True}]
    try:
        gate = wo_svc._authoritative_qc_gate(wo_svc.get(wo["workOrderId"]))
        assert "NEW_CHECK" not in gate["required"]
        assert "THICKNESS" in gate["required"]
    finally:
        FAMILY_TOLERANCES["KD_FURNITURE"] = original


def test_release_supersede_and_approval_scope(platform):
    product = platform.kd.build_sku(tenant_id="sup", kind="OPEN_SHELF")
    rel = platform.pilot.open_release(product, tenant_id="sup", family="KD_FURNITURE")
    snap2 = product_snapshot(platform.kd.build_sku(tenant_id="sup", kind="BEDSIDE_CABINET"), family="KD_FURNITURE")
    out = platform.pilot.releases.supersede(rel["releaseId"], snap2, actor="eng", tenant_id="sup")
    assert out["old"]["status"] == "SUPERSEDED"
    assert out["diff"]["changed"]
    with pytest.raises(PermissionError):
        platform.pilot.workorders.create(tenant_id="sup", release=out["old"], quantity=1, actor="ops")
    platform.pilot.releases.tamper(rel["releaseId"], "bom.csv", "hacked")
    assert platform.pilot.releases.verify(rel["releaseId"])["ok"] is False
    waiting = platform.pilot.releases.create(snap2, tenant_id="sup", created_by="eng", idempotency_key="sup:wait")
    platform.pilot.releases.validate(waiting["releaseId"])
    platform.pilot.releases.submit_approval(waiting["releaseId"], actor="eng")
    with pytest.raises(PermissionError):
        platform.pilot.releases.approve(waiting["releaseId"], actor="human", expected_release_hash="not-this-hash")


def test_receipt_idempotent_and_quarantine(platform):
    a = platform.pilot.receiving.import_receipt(
        {"supplierLot": "R1", "material": "PB_18_WHITE", "quantity": 3, "thickness": 18},
        tenant_id="recv",
        actor="ops",
        source="IMPORTED",
        idempotency_key="recv:R1",
    )
    b = platform.pilot.receiving.import_receipt(
        {"supplierLot": "R1", "material": "PB_18_WHITE", "quantity": 3, "thickness": 18},
        tenant_id="recv",
        actor="ops",
        source="IMPORTED",
        idempotency_key="recv:R1",
    )
    assert a["receiptId"] == b["receiptId"]
    q = platform.lots.quantities(a["lotId"], tenant_id="recv")
    assert q["available"] == 3
    bad = platform.pilot.receiving.import_receipt(
        {"supplierLot": "R2", "material": "PB_18_WHITE", "quantity": 2, "thickness": 18, "expectedMaterial": "OAK"},
        tenant_id="recv",
        actor="ops",
        source="IMPORTED",
        idempotency_key="recv:R2",
    )
    assert bad["quarantined"] is True
    with pytest.raises(PermissionError):
        platform.lots.reserve_sheets(bad["lotId"], tenant_id="recv", work_order_id="x", quantity=1)


def test_shipment_draft_not_booked(platform):
    log = platform.pilot.logistics
    cartons = log.instantiate_cartons(
        tenant_id="sh",
        work_order_id="wo",
        batch_id="b",
        plan={"length": 400, "width": 300, "height": 200},
        quantity=2,
        contents=[{"sku": "product", "qty": 1}],
        release_hash="rh",
    )
    assert log.pack_completeness(tenant_id="sh", work_order_id="wo", expected_qty=2)["ok"] is True
    assert log.pack_completeness(tenant_id="sh", work_order_id="wo", expected_qty=1)["code"] == "duplicate"
    assert log.pack_completeness(tenant_id="sh", work_order_id="wo", expected_qty=9)["code"] == "shortage"
    expected = dict(cartons[0]["expected"])
    log.record_measured(
        cartons[0]["cartonId"], tenant_id="sh", length=1, width=1, height=1, weight_kg=1, source="MANUAL"
    )
    assert cartons[0]["expected"] == expected
    ship = log.shipment_draft(origin="TW", destination="TPE", carton_ids=[c["cartonId"] for c in cartons])
    assert ship["submittedToCarrier"] is False
    assert ship["booked"] is False
    assert ship["shipped"] is False
    again = log.shipment_draft(origin="TW", destination="TPE", carton_ids=[c["cartonId"] for c in cartons])
    assert again["shipmentId"] == ship["shipmentId"]


def test_api_pilot_console_and_fixture_blocked(platform):
    client = TestClient(create_app(platform))
    headers = {"X-Tenant-Id": "api1"}
    assert client.get("/api/pilot/console").status_code == 400
    ok = client.get("/api/pilot/console", headers=headers)
    assert ok.status_code == 200
    assert ok.json()["liveCnc"] is False
    assert ok.json()["badges"]["LIVE_CNC"] == "BLOCKED"
    blocked = client.post(
        "/api/pilot/work-orders/nope/reserve",
        json={"allocationPolicy": "FIXTURE_AUTO_SEED"},
        headers=headers,
    )
    assert blocked.status_code == 403
    admin = client.get("/admin")
    assert "Pilot Reliability" in admin.text
    assert "LIVE_CNC" in admin.text


def test_reliability_partial_shortage_isolated_from_leftover_stock(platform):
    leftover = "pilot-real-fix-ps"
    platform.pilot.receiving.import_receipt(
        {"supplierLot": "LEFTOVER", "material": "PB_18_WHITE", "thickness": 18, "quantity": 80},
        tenant_id=leftover,
        actor="recv",
        source="MANUAL",
        idempotency_key="LEFTOVER",
    )
    result = platform.pilot.reliability.run(tenant_id="pilot-real-fix", n_orders=4)
    assert result["partialShortageRollback"] is True
    assert "partial-shortage-failed" in result["negatives"]
    assert "partial-shortage-passed" not in result["negatives"]


def test_reliability_fixture_stress(platform):
    result = platform.pilot.reliability.run(tenant_id="stress50", n_orders=50)
    assert result["label"] == "FIXTURE"
    assert result["workOrderCount"] >= 50
    assert result["operationTransitions"] >= 250
    assert result["receiptIdempotent"] is True
    assert result["quarantineBlocked"] is True
    assert result["noOversell"] is True
    assert result["materialConserved"] is True
    assert "op-before-reserve-failed" in result["negatives"]
    assert "complete-open-ops-failed" in result["negatives"]
    assert "stale-wo-failed" in result["negatives"]
    assert result["packMismatchFails"] is True
    assert result["shipmentDraft"] is True
    assert result["partialShortageRollback"] is True
    assert result["materialCompatibility"] is True
    assert result["tenantIsolation"] is True
    assert "partial-shortage-failed" in result["negatives"]
    assert "material-mismatch-failed" in result["negatives"]
    assert "tenant-isolation-failed" in result["negatives"]
    assert result["liveFactoryExecutionReady"] is False


def _wo(platform, *, tenant, kind="OPEN_SHELF"):
    product = platform.kd.build_sku(tenant_id=tenant, kind=kind)
    rel = platform.pilot.open_release(product, tenant_id=tenant, family="KD_FURNITURE")
    wo = platform.pilot.workorders.create(tenant_id=tenant, release=rel, quantity=1, actor="ops")
    return wo, rel, platform.pilot.workorders


def test_reliability_small_run_inventory_invariants(platform):
    tenant = "small-reliability"
    result = platform.pilot.reliability.run(tenant_id=tenant, n_orders=5)
    assert result["workOrderCount"] == 5
    assert result["receiptIdempotent"] and result["quarantineBlocked"]
    assert result["noOversell"] and result["materialConserved"]
    assert result["label"] == "FIXTURE" and result["liveFactoryExecutionReady"] is False
    lots = platform.lots.list(tenant_id=tenant)
    initial = [lot for lot in lots if lot.get("supplierLot") == "LOT-REL-1"]
    assert len(initial) == 1
    quantities = platform.lots.quantities(initial[0]["lotId"], tenant_id=tenant)
    assert quantities["available"] + quantities["reserved"] + quantities["consumed"] == 800
    quarantined = [lot for lot in lots if lot.get("supplierLot") == "Q1"]
    assert len(quarantined) == 1
    q = platform.lots.quantities(quarantined[0]["lotId"], tenant_id=tenant)
    assert q["reserved"] == 0 and q["consumed"] == 0 and q["conserved"]
    assert all(platform.lots.quantities(lot["lotId"], tenant_id=tenant)["conserved"] for lot in lots)
