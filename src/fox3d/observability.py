"""Pilot observability / health. Tenant-safe counters, no fake factory SLA."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fox3d.infra import utcnow
from fox3d.station import OP_CAPABILITY


def _now() -> str:
    return utcnow().isoformat()


# Published by the acceptance runner; GET never runs the probe.
CHAOS_EVIDENCE = Path(__file__).resolve().parents[2] / "docs" / "PILOT_DEPLOYMENT_ACCEPTANCE.json"


def _chaos_reference(tenant_id: str) -> dict[str, Any]:
    unavailable: dict[str, Any] = {"status": "UNAVAILABLE"}
    try:
        evidence = json.loads(CHAOS_EVIDENCE.read_text(encoding="utf-8"))
        chaos = evidence["chaos"]
        if (evidence.get("label") != "FIXTURE/CHAOS" or not isinstance(chaos, dict)
                or not isinstance(chaos.get("tenants"), list) or tenant_id not in chaos["tenants"]):
            return unavailable
        flags = ("journalHealthyBeforeTamper", "journalTamperDetected", "tamperDetectionIsolated")
        if any(not isinstance(chaos.get(k), bool) for k in flags):
            return unavailable
        return {"status": "FIXTURE" if all(chaos[k] for k in flags) else "BLOCKED_EVIDENCE",
                "source": "PILOT_DEPLOYMENT_ACCEPTANCE.json", **{k: chaos[k] for k in flags}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return unavailable


def _outbox_summary(pilot: Any, tenant_id: str) -> dict[str, Any]:
    outbox = getattr(pilot, "outbox", None)
    if outbox is None:
        return {"status": "MISSING", "openCount": None, "oldestAgeSeconds": None}
    blocked_evidence = False
    anomalies = 0
    if hasattr(outbox, "inspect_tenant_transactions"):
        inspected = outbox.inspect_tenant_transactions(tenant_id=tenant_id)
        rows = inspected.get("open") or []
        blocked_evidence = bool(inspected.get("blockedEvidence"))
        anomalies = int(inspected.get("anomalyCount") or 0)
    else:
        rows = outbox.list_open(tenant_id=tenant_id)
    open_count = len(rows) + anomalies if blocked_evidence else len(rows)
    if blocked_evidence and not rows:
        return {"status": "BLOCKED_EVIDENCE", "openCount": open_count, "oldestAgeSeconds": None}
    now = utcnow()
    ages = []
    for row in rows:
        try:
            timestamp = datetime.fromisoformat(row["at"].replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                raise ValueError("timezone required")
            ages.append(max(0.0, (now - timestamp.astimezone(timezone.utc)).total_seconds()))
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
            return {"status": "BLOCKED_EVIDENCE", "openCount": open_count, "oldestAgeSeconds": None}
    status = "BLOCKED_EVIDENCE" if rows or blocked_evidence else "REAL"
    return {"status": status, "openCount": open_count, "oldestAgeSeconds": max(ages) if ages else None}


def pilot_health(pilot: Any, *, tenant_id: str) -> dict[str, Any]:
    wos = [wo for wo in pilot.workorders.orders.values() if wo.get("tenantId") == tenant_id]
    by_state: dict[str, int] = {}
    queued_ops = 0
    for wo in wos:
        by_state[wo["state"]] = by_state.get(wo["state"], 0) + 1
        steps = [s["operation"] for s in (wo.get("traveler") or {}).get("steps") or []]
        done = {o.get("operation") for o in wo.get("ops") or [] if o.get("status") == "COMPLETED"}
        queued_ops += sum(1 for op in steps if op not in done)
    dispatcher = getattr(pilot, "dispatcher", None)
    active = expired = 0
    if dispatcher is not None:
        for lease in dispatcher.leases.values():
            if lease.get("tenantId") != tenant_id:
                continue
            if lease.get("status") == "EXPIRED":
                expired += 1
            elif lease.get("status") in {"LEASED", "ACKED", "STARTED"}:
                active += 1
    inbox = getattr(pilot, "inbox", None)
    exceptions = inbox.list(tenant_id=tenant_id) if inbox is not None else []
    shortage = sum(1 for e in exceptions if e.get("errorCode") == "MATERIAL_SHORTAGE")
    stale = sum(1 for e in exceptions if e.get("errorCode") == "STALE_RELEASE")
    packing = sum(1 for e in exceptions if e.get("errorCode") == "PACKING_MISMATCH")
    qc_rows = [c for c in pilot.qc.checks.values() if c.get("tenantId") == tenant_id]
    qc_pass = sum(1 for c in qc_rows if c.get("ok"))
    qc_fail = sum(1 for c in qc_rows if not c.get("ok"))
    rework = sum(1 for d in pilot.qc.defects.values() if d.get("tenantId") == tenant_id and d.get("disposition") == "REWORK")
    journal = getattr(pilot, "journal", None)
    integrity = journal.verify(tenant_id) if journal is not None else {"ok": False, "status": "MISSING", "label": "MISSING"}
    return {
        "tenantId": tenant_id,
        "at": _now(),
        "queuedManualOperations": queued_ops,
        "activeStationLeases": active,
        "expiredStationLeases": expired,
        "workOrdersByState": by_state,
        "reservationShortageCount": shortage,
        "staleReleaseRejects": stale,
        "qcPass": qc_pass,
        "qcFail": qc_fail,
        "qcRework": rework,
        "packingExceptions": packing,
        "journalIntegrity": integrity,
        "outboxIntegrity": _outbox_summary(pilot, tenant_id),
        "isolatedChaosProbe": _chaos_reference(tenant_id),
        "liveCnc": "BLOCKED",
        "liveLaser": "BLOCKED",
        "liveMachineControl": False,
        "latencyLabel": "local/runtime measurement",
        "notFactorySla": True,
        "capabilityMapSize": len(OP_CAPABILITY),
        "lastSuccessfulRealAcceptance": {
            "commit": None,
            "generation": None,
            "note": "filled by acceptance runner when REAL evidence is published",
        },
    }
