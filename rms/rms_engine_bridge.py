"""Unified RMS Consumer Master, Reading Entry (Prepaid/Postpaid/ST/Non-ST/Solar), and MCO workflows."""

from __future__ import annotations

import calendar
import math
import uuid
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from django.db import transaction
from django.http import HttpRequest

from billing.simulator_engines import (
    DEFAULT_TARIFF_CATEGORIES,
    DPSEngine,
    assess_defective_daily_units,
    compute_migration_opening,
    compute_postpaid_daily_bill,
)
from rms import services as db_services
from rms import storage
from rms.models import (
    MCOEventRecord,
    PostpaidReadingBillRecord,
    PrepaidConsumerRecord,
    RMSConsumerAccount,
    SolarConsumerRecord,
)


def _new_mco_id() -> str:
    return f"MCO-{uuid.uuid4().hex[:8].upper()}"


def _ensure_session_rms_keys(state: Dict[str, Any]) -> None:
    state.setdefault("rms_consumers", {})
    state.setdefault("mco_events", [])
    state.setdefault("postpaid_bills", [])


def _sync_session_from_legacy(request: HttpRequest) -> None:
    """Ensure any demo/onboarded solar or prepaid consumers also appear in Consumer Master."""
    state = storage._get_session_state(request)
    _ensure_session_rms_keys(state)
    changed = False
    for cid, sc in state.get("solar_consumers", {}).items():
        if cid not in state["rms_consumers"]:
            state["rms_consumers"][cid] = {
                "consumer_id": cid,
                "name": sc.get("name") or cid,
                "address": sc.get("address") or "Sector 4, Zone North",
                "tariff_category": sc.get("tariff_category", "RES-101"),
                "billing_mode": "PREPAID",
                "consumer_type": "NON_ST",
                "has_solar_net_meter": True,
                "meter_number": sc.get("meter_number", "SM-SOLAR"),
                "sanctioned_load_kw": sc.get("sanctioned_load_kw", 5.0),
                "solar_capacity_kw": sc.get("solar_capacity_kw", 5.0),
                "current_reading": sc.get("last_import_cumulative_kwh") or 0.0,
                "arrear_balance": 0.0,
                "wallet_balance": 0.0,
                "security_deposit": 0.0,
                "current_billing_month": sc.get("billing_cycle", "2026-12"),
                "six_month_total_units": None,
                "prev_month_units": None,
                "annual_reference_units": None,
                "status": sc.get("status", "ACTIVE"),
            }
            changed = True
    for cid, pc in state.get("prepaid_consumers", {}).items():
        if cid not in state["rms_consumers"]:
            state["rms_consumers"][cid] = {
                "consumer_id": cid,
                "name": pc.get("name") or cid,
                "address": pc.get("address") or "Sector 4, Zone North",
                "tariff_category": pc.get("category_id", "RES-101"),
                "billing_mode": "PREPAID",
                "consumer_type": "NON_ST",
                "has_solar_net_meter": False,
                "meter_number": f"SM-{cid}",
                "sanctioned_load_kw": pc.get("load_kw", 2.0),
                "solar_capacity_kw": 0.0,
                "current_reading": pc.get("last_reading", 0.0),
                "arrear_balance": pc.get("arrear_balance", 0.0),
                "wallet_balance": pc.get("wallet_balance", 0.0),
                "security_deposit": 0.0,
                "current_billing_month": pc.get("current_billing_month", "2026-12"),
                "six_month_total_units": None,
                "prev_month_units": None,
                "annual_reference_units": None,
                "status": pc.get("status", "ACTIVE"),
            }
            changed = True
    if changed:
        storage._save_session_state(request, state)


def list_rms_consumers(
    request: HttpRequest,
    *,
    billing_mode: str = "",
    consumer_type: str = "",
    solar_only: bool = False,
) -> List[Dict[str, Any]]:
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        _sync_session_from_legacy(request)
        state = storage._get_session_state(request)
        items = list(reversed(list(state["rms_consumers"].values())))
        # Keep wallet/arrear/reading fresh from prepaid/solar stores if present
        out = []
        for item in items:
            d = dict(item)
            cid = d["consumer_id"]
            if cid in state.get("prepaid_consumers", {}):
                pc = state["prepaid_consumers"][cid]
                d["wallet_balance"] = pc["wallet_balance"]
                d["arrear_balance"] = pc["arrear_balance"]
                d["current_reading"] = pc["last_reading"]
                d["status"] = pc["status"]
            if cid in state.get("solar_consumers", {}):
                d["has_solar_net_meter"] = True
                d["energy_credit_balance_kwh"] = state["solar_consumers"][cid]["energy_credit_balance_kwh"]
            if billing_mode and d["billing_mode"] != billing_mode:
                continue
            if consumer_type and d["consumer_type"] != consumer_type:
                continue
            if solar_only and not d["has_solar_net_meter"]:
                continue
            out.append(d)
        return out

    qs = RMSConsumerAccount.objects.all()
    if billing_mode:
        qs = qs.filter(billing_mode=billing_mode)
    if consumer_type:
        qs = qs.filter(consumer_type=consumer_type)
    if solar_only:
        qs = qs.filter(has_solar_net_meter=True)

    items = []
    for c in qs:
        d = {
            "consumer_id": c.consumer_id,
            "name": c.name,
            "address": c.address,
            "tariff_category": c.tariff_category,
            "billing_mode": c.billing_mode,
            "consumer_type": c.consumer_type,
            "has_solar_net_meter": c.has_solar_net_meter,
            "meter_number": c.meter_number,
            "sanctioned_load_kw": c.sanctioned_load_kw,
            "solar_capacity_kw": c.solar_capacity_kw,
            "current_reading": c.current_reading,
            "arrear_balance": c.arrear_balance,
            "wallet_balance": c.wallet_balance,
            "security_deposit": c.security_deposit,
            "current_billing_month": c.current_billing_month,
            "six_month_total_units": c.six_month_total_units,
            "prev_month_units": c.prev_month_units,
            "annual_reference_units": c.annual_reference_units,
            "status": c.status,
        }
        sc = SolarConsumerRecord.objects.filter(consumer_id=c.consumer_id).first()
        if sc:
            d["energy_credit_balance_kwh"] = sc.energy_credit_balance_kwh
        pc = PrepaidConsumerRecord.objects.filter(consumer_id=c.consumer_id).first()
        if pc:
            d["wallet_balance"] = pc.wallet_balance
            d["arrear_balance"] = pc.arrear_balance
            d["current_reading"] = pc.last_reading
            d["status"] = pc.status
        items.append(d)
    return items


def register_rms_consumer(request: HttpRequest, **data: Any) -> Dict[str, Any]:
    cid = data["consumer_id"].strip()
    if not cid:
        raise ValueError("Consumer ID is required.")

    billing_mode = data.get("billing_mode", "POSTPAID").upper()
    consumer_type = data.get("consumer_type", "NON_ST").upper()
    has_solar = bool(data.get("has_solar_net_meter", False))
    meter_no = data.get("meter_number", f"MTR-{cid}").strip()
    load_kw = float(data.get("sanctioned_load_kw", 2.0))
    solar_kw = float(data.get("solar_capacity_kw", 0.0)) if has_solar else 0.0
    curr_read = float(data.get("current_reading", 0.0))
    arrear = float(data.get("arrear_balance", 0.0))
    wallet = float(data.get("wallet_balance", 0.0))
    sec_dep = float(data.get("security_deposit", 0.0))
    cycle = data.get("current_billing_month", "2026-12").strip()
    tariff_cat = data.get("tariff_category", "RES-101")

    if load_kw <= 0:
        raise ValueError("Sanctioned load must be greater than zero.")

    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        _ensure_session_rms_keys(state)
        if cid in state["rms_consumers"]:
            raise ValueError(f"Consumer {cid} already exists.")
        rec = {
            "consumer_id": cid,
            "name": data.get("name", cid).strip(),
            "address": data.get("address", "Sector 4, Zone North").strip(),
            "tariff_category": tariff_cat,
            "billing_mode": billing_mode,
            "consumer_type": consumer_type,
            "has_solar_net_meter": has_solar,
            "meter_number": meter_no,
            "sanctioned_load_kw": load_kw,
            "solar_capacity_kw": solar_kw,
            "current_reading": curr_read,
            "arrear_balance": arrear,
            "wallet_balance": wallet,
            "security_deposit": sec_dep,
            "current_billing_month": cycle,
            "six_month_total_units": data.get("six_month_total_units"),
            "prev_month_units": data.get("prev_month_units"),
            "annual_reference_units": data.get("annual_reference_units"),
            "status": "ACTIVE",
        }
        state["rms_consumers"][cid] = rec
        if billing_mode == "PREPAID" and cid not in state["prepaid_consumers"]:
            state["prepaid_consumers"][cid] = {
                "consumer_id": cid,
                "name": rec["name"],
                "address": rec["address"],
                "category_id": tariff_cat,
                "wallet_balance": wallet,
                "arrear_balance": arrear,
                "load_kw": load_kw,
                "installment_daily": round(arrear / 365.0, 2) if arrear > 0 else 0.0,
                "installment_recovery_days": 365 if arrear > 0 else 0,
                "last_reading": curr_read,
                "current_billing_month": cycle,
                "status": "ACTIVE",
                "negative_days": 0,
                "amendments": [],
                "conversion_details": None,
            }
            state["prepaid_readings"].setdefault(cid, [])
            state["prepaid_ledger"].setdefault(cid, [])
            state["prepaid_settlements"].setdefault(cid, [])
        if has_solar and cid not in state["solar_consumers"]:
            storage.create_solar_consumer(
                request,
                consumer_id=cid,
                meter_number=meter_no,
                name=rec["name"],
                address=rec["address"],
                tariff_category=tariff_cat,
                billing_cycle=cycle,
                sanctioned_load_kw=load_kw,
                solar_capacity_kw=max(1.0, solar_kw),
                last_import_cumulative_kwh=curr_read,
                last_export_cumulative_kwh=0.0,
            )
        storage._save_session_state(request, state)
        return rec

    with transaction.atomic():
        if RMSConsumerAccount.objects.filter(consumer_id=cid).exists():
            raise ValueError(f"Consumer {cid} already exists.")
        db_services.ensure_default_tariffs()
        obj = RMSConsumerAccount.objects.create(
            consumer_id=cid,
            name=data.get("name", cid).strip(),
            address=data.get("address", "Sector 4, Zone North").strip(),
            tariff_category=tariff_cat,
            billing_mode=billing_mode,
            consumer_type=consumer_type,
            has_solar_net_meter=has_solar,
            meter_number=meter_no,
            sanctioned_load_kw=load_kw,
            solar_capacity_kw=solar_kw,
            current_reading=curr_read,
            arrear_balance=arrear,
            wallet_balance=wallet,
            security_deposit=sec_dep,
            current_billing_month=cycle,
            six_month_total_units=data.get("six_month_total_units"),
            prev_month_units=data.get("prev_month_units"),
            annual_reference_units=data.get("annual_reference_units"),
        )
        if billing_mode == "PREPAID" and not PrepaidConsumerRecord.objects.filter(consumer_id=cid).exists():
            PrepaidConsumerRecord.objects.create(
                consumer_id=cid,
                name=obj.name,
                address=obj.address,
                category_id=tariff_cat,
                wallet_balance=wallet,
                arrear_balance=arrear,
                load_kw=load_kw,
                installment_daily=round(arrear / 365.0, 2) if arrear > 0 else 0.0,
                installment_recovery_days=365 if arrear > 0 else 0,
                last_reading=curr_read,
                current_billing_month=cycle,
            )
        if has_solar and not SolarConsumerRecord.objects.filter(consumer_id=cid).exists():
            SolarConsumerRecord.objects.create(
                consumer_id=cid,
                meter_number=meter_no,
                name=obj.name,
                address=obj.address,
                solar_connection_flag=True,
                tariff_category=tariff_cat,
                billing_cycle=cycle,
                sanctioned_load_kw=load_kw,
                solar_capacity_kw=max(1.0, solar_kw),
                last_import_cumulative_kwh=curr_read,
                last_export_cumulative_kwh=0.0,
            )
    return {"consumer_id": obj.consumer_id, "billing_mode": obj.billing_mode}


def seed_full_rms_demo(request: HttpRequest) -> Dict[str, int]:
    """Seed representative Postpaid (Non-ST & ST), Prepaid, and Solar Net-Meter accounts across all screens."""
    res = storage.seed_demo(request)
    created_rms = 0
    demo_accounts = [
        {
            "consumer_id": "C-POST-101",
            "name": "Suresh Prasad",
            "address": "Sector 4, Zone North",
            "tariff_category": "RES-101",
            "billing_mode": "POSTPAID",
            "consumer_type": "NON_ST",
            "has_solar_net_meter": False,
            "meter_number": "MTR-ZN-101",
            "sanctioned_load_kw": 3.0,
            "current_reading": 1240.0,
            "arrear_balance": 850.0,
            "security_deposit": 1200.0,
            "six_month_total_units": 1440.0,
            "prev_month_units": 260.0,
            "annual_reference_units": 2880.0,
        },
        {
            "consumer_id": "C-ST-202",
            "name": "Apex Cold Storage",
            "address": "Industrial Park Phase II",
            "tariff_category": "IND-401",
            "billing_mode": "POSTPAID",
            "consumer_type": "ST",
            "has_solar_net_meter": False,
            "meter_number": "HT-MTR-202",
            "sanctioned_load_kw": 25.0,
            "current_reading": 18500.0,
            "arrear_balance": 0.0,
            "security_deposit": 15000.0,
            "six_month_total_units": 18000.0,
            "prev_month_units": 3100.0,
            "annual_reference_units": 36000.0,
        },
    ]
    existing_ids = {c["consumer_id"] for c in list_rms_consumers(request)}
    for acc in demo_accounts:
        if acc["consumer_id"] not in existing_ids:
            register_rms_consumer(request, **acc)
            created_rms += 1

    # Ensure SOL-100245 and PRE-KNO-001 are available across Consumer Master, Solar, Prepaid, Readings, MCO, & Assessments
    if storage.get_storage_mode(request) == storage.DB_MODE:
        for sc in SolarConsumerRecord.objects.all():
            if not RMSConsumerAccount.objects.filter(consumer_id=sc.consumer_id).exists():
                RMSConsumerAccount.objects.create(
                    consumer_id=sc.consumer_id,
                    name=sc.name or sc.consumer_id,
                    address=sc.address or "Sector 4, Zone North",
                    tariff_category=sc.tariff_category,
                    billing_mode="PREPAID",
                    consumer_type="NON_ST",
                    has_solar_net_meter=True,
                    meter_number=sc.meter_number,
                    sanctioned_load_kw=sc.sanctioned_load_kw,
                    solar_capacity_kw=sc.solar_capacity_kw,
                    current_reading=sc.last_import_cumulative_kwh or 0.0,
                    wallet_balance=500.0,
                    current_billing_month=sc.billing_cycle,
                )
            if not PrepaidConsumerRecord.objects.filter(consumer_id=sc.consumer_id).exists():
                PrepaidConsumerRecord.objects.create(
                    consumer_id=sc.consumer_id,
                    name=sc.name or sc.consumer_id,
                    address=sc.address or "Sector 4, Zone North",
                    category_id=sc.tariff_category,
                    wallet_balance=500.0,
                    arrear_balance=0.0,
                    load_kw=sc.sanctioned_load_kw,
                    last_reading=sc.last_import_cumulative_kwh or 0.0,
                    current_billing_month=sc.billing_cycle,
                )
        for pc in PrepaidConsumerRecord.objects.all():
            if not RMSConsumerAccount.objects.filter(consumer_id=pc.consumer_id).exists():
                RMSConsumerAccount.objects.create(
                    consumer_id=pc.consumer_id,
                    name=pc.name,
                    address=pc.address,
                    tariff_category=pc.category_id,
                    billing_mode="PREPAID",
                    consumer_type="NON_ST",
                    has_solar_net_meter=False,
                    meter_number=f"SM-{pc.consumer_id}",
                    sanctioned_load_kw=pc.load_kw,
                    current_reading=pc.last_reading,
                    arrear_balance=pc.arrear_balance,
                    wallet_balance=pc.wallet_balance,
                    current_billing_month=pc.current_billing_month,
                    status=pc.status,
                )
    else:
        _sync_session_from_legacy(request)
        state = storage._get_session_state(request)
        for cid, sc in state.get("solar_consumers", {}).items():
            if cid not in state["prepaid_consumers"]:
                state["prepaid_consumers"][cid] = {
                    "consumer_id": cid,
                    "name": sc.get("name") or cid,
                    "address": sc.get("address") or "Sector 4, Zone North",
                    "category_id": sc.get("tariff_category", "RES-101"),
                    "wallet_balance": 500.0,
                    "arrear_balance": 0.0,
                    "load_kw": sc.get("sanctioned_load_kw", 5.0),
                    "installment_daily": 0.0,
                    "installment_recovery_days": 0,
                    "last_reading": sc.get("last_import_cumulative_kwh") or 0.0,
                    "current_billing_month": sc.get("billing_cycle", "2026-12"),
                    "status": "ACTIVE",
                    "negative_days": 0,
                    "amendments": [],
                    "conversion_details": None,
                }
                state["prepaid_readings"].setdefault(cid, [])
                state["prepaid_ledger"].setdefault(cid, [])
                state["prepaid_settlements"].setdefault(cid, [])
            if cid in state["rms_consumers"] and state["rms_consumers"][cid]["wallet_balance"] == 0.0:
                state["rms_consumers"][cid]["wallet_balance"] = 500.0
        storage._save_session_state(request, state)

    return {**res, "rms_created": created_rms}


def ensure_demo_present(request: HttpRequest) -> None:
    """Auto-seed demo consumers on first load so every screen has a live consumer ready."""
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        _ensure_session_rms_keys(state)
        if not state.get("auto_seeded") and not state["rms_consumers"] and not state["solar_consumers"]:
            state["auto_seeded"] = True
            storage._save_session_state(request, state)
            seed_full_rms_demo(request)
        return

    if RMSConsumerAccount.objects.count() == 0 and SolarConsumerRecord.objects.count() == 0:
        seed_full_rms_demo(request)


def _get_rms_consumer_dict(request: HttpRequest, consumer_id: str) -> Dict[str, Any]:
    all_c = list_rms_consumers(request)
    match = next((c for c in all_c if c["consumer_id"] == consumer_id), None)
    if not match:
        raise ValueError(f"Consumer '{consumer_id}' not found in Consumer Master.")
    return match


def _update_rms_consumer_fields(request: HttpRequest, consumer_id: str, **updates: Any) -> None:
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        _ensure_session_rms_keys(state)
        if consumer_id in state["rms_consumers"]:
            state["rms_consumers"][consumer_id].update(updates)
            storage._save_session_state(request, state)
        return
    RMSConsumerAccount.objects.filter(consumer_id=consumer_id).update(**updates)


def list_postpaid_bills(request: HttpRequest, consumer_id: Optional[str] = None) -> List[Dict[str, Any]]:
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        _ensure_session_rms_keys(state)
        bills = list(reversed(state["postpaid_bills"]))
        return [b for b in bills if not consumer_id or b["consumer_id"] == consumer_id]

    qs = PostpaidReadingBillRecord.objects.all()
    if consumer_id:
        qs = qs.filter(consumer_id=consumer_id)
    return [
        {
            "consumer_id": b.consumer_id,
            "reading_date": b.reading_date,
            "billing_days": b.billing_days,
            "meter_status": b.meter_status,
            "assessment_tier": b.assessment_tier,
            "previous_reading": b.previous_reading,
            "current_reading": b.current_reading,
            "units_billed": b.units_billed,
            "max_demand_kw": b.max_demand_kw,
            "billing_demand_kw": b.billing_demand_kw,
            "ec_calculation": b.ec_calculation,
            "gross_ec": b.gross_ec,
            "ec_subsidy": b.ec_subsidy,
            "energy_charge": b.energy_charge,
            "gross_fc": b.gross_fc,
            "fc_subsidy": b.fc_subsidy,
            "fixed_charge": b.fixed_charge,
            "demand_charge": b.demand_charge,
            "gross_ed": b.gross_ed,
            "ed_subsidy": b.ed_subsidy,
            "duty": b.duty,
            "total_amount": b.total_amount,
            "remarks": b.remarks,
        }
        for b in qs[:100]
    ]


def list_mco_events(request: HttpRequest, consumer_id: Optional[str] = None) -> List[Dict[str, Any]]:
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        _ensure_session_rms_keys(state)
        evts = list(reversed(state["mco_events"]))
        return [e for e in evts if not consumer_id or e["consumer_id"] == consumer_id]

    qs = MCOEventRecord.objects.all()
    if consumer_id:
        qs = qs.filter(consumer_id=consumer_id)
    return [
        {
            "mco_id": e.mco_id,
            "consumer_id": e.consumer_id,
            "mco_type": e.mco_type,
            "mco_date": e.mco_date,
            "old_meter_number": e.old_meter_number,
            "old_final_reading": e.old_final_reading,
            "arrear_at_mco": e.arrear_at_mco,
            "security_deposit": e.security_deposit,
            "new_meter_number": e.new_meter_number,
            "new_initial_reading": e.new_initial_reading,
            "remarks": e.remarks,
            "details": e.details,
        }
        for e in qs[:100]
    ]


def _record_mco_event(request: HttpRequest, event: Dict[str, Any]) -> None:
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        _ensure_session_rms_keys(state)
        state["mco_events"].append(event)
        storage._save_session_state(request, state)
        return
    MCOEventRecord.objects.create(**event)


# =====================================================================
# UNIFIED READING ENTRY & DAILY BILLING
# =====================================================================


def process_unified_reading(
    request: HttpRequest,
    *,
    consumer_id: str,
    reading_date: str,
    billing_days: int = 1,
    reading_available: bool = True,
    meter_status: str = "OK",
    entry_mode: str = "STANDARD",
    current_reading: Optional[float] = None,
    units_normal: float = 0.0,
    units_offpeak: float = 0.0,
    units_peak: float = 0.0,
    max_demand_kw: float = 0.0,
    six_month_total_units: Optional[float] = None,
    prev_month_units: Optional[float] = None,
    annual_reference_units: Optional[float] = None,
    # Solar net-meter inputs
    solar_source_type: str = "INTERVAL",
    daily_import_kwh: Optional[float] = None,
    daily_export_kwh: Optional[float] = None,
    import_cumulative_kwh: Optional[float] = None,
    export_cumulative_kwh: Optional[float] = None,
    solar_generation_kwh: Optional[float] = None,
) -> Dict[str, Any]:
    """Process reading entry for any RMS consumer (Prepaid, Postpaid, ST, Non-ST, Solar)."""
    consumer = _get_rms_consumer_dict(request, consumer_id)
    tariffs = {t["cat_id"]: t for t in storage.list_tariffs(request)}
    tariff = tariffs.get(consumer["tariff_category"]) or DEFAULT_TARIFF_CATEGORIES["RES-101"]

    dt = datetime.strptime(reading_date, "%Y-%m-%d")
    days_in_month = calendar.monthrange(dt.year, dt.month)[1]

    # 1. Solar Net-Metering branch when consumer has solar net-meter attribute and solar reading is submitted
    if consumer["has_solar_net_meter"] and entry_mode == "SOLAR_NET_METER":
        out = storage.submit_solar_daily(
            request,
            consumer_id,
            reading_date=reading_date,
            source_type=solar_source_type,
            meter_status=meter_status if meter_status in ("OK", "MISSING", "COMM_FAILURE") else "OK",
            daily_import_kwh=daily_import_kwh,
            daily_export_kwh=daily_export_kwh,
            import_cumulative_kwh=import_cumulative_kwh,
            export_cumulative_kwh=export_cumulative_kwh,
            max_demand_kw=max_demand_kw,
            solar_generation_kwh=solar_generation_kwh,
        )
        if out["status"] == "POSTED":
            _update_rms_consumer_fields(
                request,
                consumer_id,
                current_reading=out["consumer_state"].get("last_import_cumulative_kwh")
                or consumer["current_reading"],
            )
        return {"flow": "SOLAR_NET_METER", **out}

    # 2. PREPAID Reading Entry (API Reading Available Yes/No + Non-Com + 3-Tier Defective)
    if consumer["billing_mode"] == "PREPAID":
        if not reading_available:
            # Reading unavailable -> take the SAME reading and proceed as Non-Com
            log = storage.post_prepaid_dcc(
                request,
                consumer_id,
                reading_date=reading_date,
                units_normal=0.0,
                units_offpeak=0.0,
                units_peak=0.0,
                max_demand=max_demand_kw,
                is_non_com=True,
                reading_status="NON_COM",
            )
            return {"flow": "PREPAID_NON_COM", "log": log}

        if meter_status == "DEFECTIVE":
            assessed = assess_defective_daily_units(
                days_in_month=days_in_month,
                billing_days=billing_days,
                six_month_total_units=six_month_total_units
                if six_month_total_units is not None
                else consumer.get("six_month_total_units"),
                prev_month_units=prev_month_units
                if prev_month_units is not None
                else consumer.get("prev_month_units"),
                annual_reference_units=annual_reference_units
                if annual_reference_units is not None
                else consumer.get("annual_reference_units"),
            )
            log = storage.post_prepaid_dcc(
                request,
                consumer_id,
                reading_date=reading_date,
                units_normal=assessed["units"],
                units_offpeak=0.0,
                units_peak=0.0,
                max_demand=max_demand_kw,
                is_non_com=False,
                reading_status="DEFECTIVE",
                assessment_note=assessed["tier"],
            )
            _update_rms_consumer_fields(
                request,
                consumer_id,
                current_reading=round(consumer["current_reading"] + assessed["units"], 2),
            )
            return {
                "flow": "PREPAID_DEFECTIVE",
                "assessment": assessed,
                "log": log,
            }

        # Standard Prepaid OK reading (either cumulative reading delta or ToD units)
        if current_reading is not None and entry_mode == "CUMULATIVE":
            prev_r = float(consumer["current_reading"])
            if float(current_reading) < prev_r:
                raise ValueError(
                    f"Current reading ({current_reading}) cannot be less than previous reading ({prev_r})."
                )
            units_normal = round(float(current_reading) - prev_r, 2)
            units_offpeak = 0.0
            units_peak = 0.0

        log = storage.post_prepaid_dcc(
            request,
            consumer_id,
            reading_date=reading_date,
            units_normal=units_normal,
            units_offpeak=units_offpeak,
            units_peak=units_peak,
            max_demand=max_demand_kw,
            is_non_com=False,
        )
        _update_rms_consumer_fields(
            request,
            consumer_id,
            current_reading=round(consumer["current_reading"] + log["Total Units"], 2),
        )
        return {"flow": "PREPAID_OK", "log": log}

    # 3. POSTPAID Reading Entry (ST & Non-ST, Actual Reading vs 3-Tier Defective)
    prev_r = float(consumer["current_reading"])
    if meter_status == "DEFECTIVE":
        assessed = assess_defective_daily_units(
            days_in_month=days_in_month,
            billing_days=billing_days,
            six_month_total_units=six_month_total_units
            if six_month_total_units is not None
            else consumer.get("six_month_total_units"),
            prev_month_units=prev_month_units
            if prev_month_units is not None
            else consumer.get("prev_month_units"),
            annual_reference_units=annual_reference_units
            if annual_reference_units is not None
            else consumer.get("annual_reference_units"),
        )
        units = assessed["units"]
        new_r = round(prev_r + units, 2)
        tier = assessed["tier"]
        remarks = f"Defective Meter ({tier})"
    else:
        if current_reading is not None and entry_mode == "CUMULATIVE":
            curr_val = float(current_reading)
            if not math.isfinite(curr_val) or curr_val < prev_r:
                raise ValueError(
                    f"Current reading ({curr_val}) cannot be less than previous reading ({prev_r})."
                )
            units = round(curr_val - prev_r, 2)
            new_r = curr_val
        else:
            units = round(float(units_normal) + float(units_offpeak) + float(units_peak), 2)
            if units < 0:
                raise ValueError("Consumption units cannot be negative.")
            new_r = round(prev_r + units, 2)
        tier = "Actual Meter Reading"
        remarks = f"Postpaid {consumer['consumer_type']} Daily Billing"

    bill = compute_postpaid_daily_bill(
        consumer_type=consumer["consumer_type"],
        load_kw=consumer["sanctioned_load_kw"],
        tariff=tariff,
        units=units,
        max_demand_kw=max_demand_kw,
        reading_date=reading_date,
        billing_days=billing_days,
    )

    ec_calc = " + ".join(b["desc"] for b in bill["slab_breakup"]) if bill["slab_breakup"] else "0u"
    bill_entry = {
        "consumer_id": consumer_id,
        "reading_date": reading_date,
        "billing_days": billing_days,
        "meter_status": meter_status,
        "assessment_tier": tier,
        "previous_reading": prev_r,
        "current_reading": new_r,
        "units_billed": bill["units"],
        "max_demand_kw": max_demand_kw,
        "billing_demand_kw": bill["billing_demand_kw"],
        "ec_calculation": f"{ec_calc} = Rs.{bill['gross_ec']:.2f}",
        "gross_ec": bill["gross_ec"],
        "ec_subsidy": bill["subsidy"],
        "energy_charge": bill["net_ec"],
        "gross_fc": bill["gross_fc"],
        "fc_subsidy": bill["fc_subsidy"],
        "fixed_charge": bill["fixed_charge"],
        "demand_charge": bill["demand_charge"],
        "gross_ed": bill["gross_ed"],
        "ed_subsidy": bill["ed_subsidy"],
        "duty": bill["duty"],
        "total_amount": bill["total_amount"],
        "remarks": remarks,
    }
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        _ensure_session_rms_keys(state)
        state["postpaid_bills"].append(bill_entry)
        storage._save_session_state(request, state)
    else:
        PostpaidReadingBillRecord.objects.create(**bill_entry)

    _update_rms_consumer_fields(
        request,
        consumer_id,
        current_reading=new_r,
        arrear_balance=round(float(consumer["arrear_balance"]) + bill["total_amount"], 2),
    )
    return {"flow": "POSTPAID", "bill": bill_entry}


# =====================================================================
# METER CHANGE ORDER (MCO) & CONVERSIONS
# =====================================================================


def execute_mco_postpaid_to_prepaid(
    request: HttpRequest,
    *,
    consumer_id: str,
    mco_date: date,
    old_meter_number: str,
    prev_billed_reading: float,
    old_final_reading: float,
    arrear_at_mco: float,
    security_deposit: float,
    new_meter_number: str,
    new_initial_reading: float = 0.0,
    dps_principal: float = 0.0,
    prior_due_date: Optional[date] = None,
    recovery_days: int = 365,
) -> Dict[str, Any]:
    """MCO screen: close postpaid meter with final reading/arrear and start smart prepaid."""
    consumer = _get_rms_consumer_dict(request, consumer_id)
    if consumer["billing_mode"] == "PREPAID":
        raise ValueError(f"Consumer {consumer_id} is already in PREPAID mode.")
    if float(old_final_reading) < float(prev_billed_reading):
        raise ValueError("Final MCO reading cannot be below previous billed reading.")
    if not new_meter_number.strip():
        raise ValueError("New Smart Meter Serial Number is required.")

    tariffs = {t["cat_id"]: t for t in storage.list_tariffs(request)}
    tariff = tariffs.get(consumer["tariff_category"]) or DEFAULT_TARIFF_CATEGORIES["RES-101"]

    dps_amt = (
        DPSEngine.calculate(dps_principal, prior_due_date, mco_date)["dps"]
        if dps_principal > 0 and prior_due_date is not None
        else 0.0
    )
    mig = compute_migration_opening(
        old_acc=consumer_id,
        old_arrear=float(arrear_at_mco) + float(dps_principal) + dps_amt,
        security_dep=float(security_deposit),
        load=float(consumer["sanctioned_load_kw"]),
        prev_r=float(prev_billed_reading),
        mig_r=float(old_final_reading),
        mig_date=mco_date,
        tariff=tariff,
        recovery_days=recovery_days,
    )
    mig["pdf_details"]["dps"] = dps_amt
    mig["pdf_details"]["old_meter"] = old_meter_number
    mig["pdf_details"]["new_meter"] = new_meter_number.strip()

    # Register/convert prepaid record using exact consumer_id so continuity holds
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        _ensure_session_rms_keys(state)
        state["prepaid_consumers"][consumer_id] = {
            "consumer_id": consumer_id,
            "name": consumer["name"],
            "address": consumer["address"],
            "category_id": consumer["tariff_category"],
            "wallet_balance": mig["new_wallet"],
            "arrear_balance": mig["new_arrear"],
            "load_kw": consumer["sanctioned_load_kw"],
            "installment_daily": mig["installment"]["daily"],
            "installment_recovery_days": mig["installment"]["recovery_days"],
            "last_reading": float(new_initial_reading),
            "current_billing_month": mig["start_month"],
            "status": "ACTIVE",
            "negative_days": 0,
            "amendments": [
                {
                    "Date": str(mco_date),
                    "Type": "MCO",
                    "Details": f"Postpaid ({old_meter_number} @ {old_final_reading}) -> Prepaid ({new_meter_number} @ {new_initial_reading})",
                }
            ],
            "conversion_details": mig["pdf_details"],
        }
        state["prepaid_readings"].setdefault(consumer_id, [])
        state["prepaid_ledger"].setdefault(consumer_id, []).append(
            {
                "entry_date": str(mco_date),
                "description": f"MCO Conversion ({old_meter_number} -> {new_meter_number})",
                "amount": mig["new_wallet"],
                "entry_type": "CREDIT" if mig["new_wallet"] > 0 else "INFO",
                "running_balance": mig["new_wallet"],
            }
        )
        state["prepaid_settlements"].setdefault(consumer_id, [])
        storage._save_session_state(request, state)
    else:
        PrepaidConsumerRecord.objects.update_or_create(
            consumer_id=consumer_id,
            defaults={
                "name": consumer["name"],
                "address": consumer["address"],
                "category_id": consumer["tariff_category"],
                "wallet_balance": mig["new_wallet"],
                "arrear_balance": mig["new_arrear"],
                "load_kw": consumer["sanctioned_load_kw"],
                "installment_daily": mig["installment"]["daily"],
                "installment_recovery_days": mig["installment"]["recovery_days"],
                "last_reading": float(new_initial_reading),
                "current_billing_month": mig["start_month"],
                "conversion_details": mig["pdf_details"],
            },
        )

    _update_rms_consumer_fields(
        request,
        consumer_id,
        billing_mode="PREPAID",
        meter_number=new_meter_number.strip(),
        current_reading=float(new_initial_reading),
        wallet_balance=mig["new_wallet"],
        arrear_balance=mig["new_arrear"],
        security_deposit=float(security_deposit),
        current_billing_month=mig["start_month"],
    )

    mco_event = {
        "mco_id": _new_mco_id(),
        "consumer_id": consumer_id,
        "mco_type": "POSTPAID_TO_PREPAID",
        "mco_date": str(mco_date),
        "old_meter_number": old_meter_number,
        "old_final_reading": float(old_final_reading),
        "arrear_at_mco": float(arrear_at_mco) + dps_amt,
        "security_deposit": float(security_deposit),
        "new_meter_number": new_meter_number.strip(),
        "new_initial_reading": float(new_initial_reading),
        "remarks": f"Opened Prepaid: Wallet Rs.{mig['new_wallet']:.2f}, Arrear Rs.{mig['new_arrear']:.2f}",
        "details": mig["pdf_details"],
    }
    _record_mco_event(request, mco_event)
    return mco_event


def execute_mco_net_meter_conversion(
    request: HttpRequest,
    *,
    consumer_id: str,
    mco_date: str,
    new_meter_number: str,
    solar_capacity_kw: float,
    initial_import_cumulative: float = 0.0,
    initial_export_cumulative: float = 0.0,
    old_final_reading: float = 0.0,
) -> Dict[str, Any]:
    """Enable Solar Net-Metering attribute on an existing RMS consumer via MCO."""
    consumer = _get_rms_consumer_dict(request, consumer_id)
    if solar_capacity_kw <= 0:
        raise ValueError("Solar plant capacity must be greater than zero.")
    if not new_meter_number.strip():
        raise ValueError("Bidirectional net-meter serial number is required.")

    old_meter = consumer["meter_number"]
    if storage.get_storage_mode(request) == storage.SESSION_MODE:
        state = storage._get_session_state(request)
        if consumer_id not in state["solar_consumers"]:
            storage.create_solar_consumer(
                request,
                consumer_id=consumer_id,
                meter_number=new_meter_number.strip(),
                name=consumer["name"],
                address=consumer["address"],
                tariff_category=consumer["tariff_category"],
                solar_commissioning_date=mco_date,
                billing_cycle=consumer["current_billing_month"],
                sanctioned_load_kw=consumer["sanctioned_load_kw"],
                solar_capacity_kw=float(solar_capacity_kw),
                last_import_cumulative_kwh=float(initial_import_cumulative),
                last_export_cumulative_kwh=float(initial_export_cumulative),
            )
    else:
        SolarConsumerRecord.objects.update_or_create(
            consumer_id=consumer_id,
            defaults={
                "meter_number": new_meter_number.strip(),
                "name": consumer["name"],
                "address": consumer["address"],
                "solar_connection_flag": True,
                "tariff_category": consumer["tariff_category"],
                "solar_commissioning_date": mco_date,
                "billing_cycle": consumer["current_billing_month"],
                "sanctioned_load_kw": consumer["sanctioned_load_kw"],
                "solar_capacity_kw": float(solar_capacity_kw),
                "last_import_cumulative_kwh": float(initial_import_cumulative),
                "last_export_cumulative_kwh": float(initial_export_cumulative),
            },
        )

    _update_rms_consumer_fields(
        request,
        consumer_id,
        has_solar_net_meter=True,
        solar_capacity_kw=float(solar_capacity_kw),
        meter_number=new_meter_number.strip(),
        current_reading=float(initial_import_cumulative),
    )

    mco_event = {
        "mco_id": _new_mco_id(),
        "consumer_id": consumer_id,
        "mco_type": "NET_METER_CONV",
        "mco_date": mco_date,
        "old_meter_number": old_meter,
        "old_final_reading": float(old_final_reading),
        "arrear_at_mco": float(consumer["arrear_balance"]),
        "security_deposit": float(consumer["security_deposit"]),
        "new_meter_number": new_meter_number.strip(),
        "new_initial_reading": float(initial_import_cumulative),
        "remarks": f"Net-Meter enabled ({solar_capacity_kw} kW solar plant)",
        "details": {"solar_capacity_kw": float(solar_capacity_kw)},
    }
    _record_mco_event(request, mco_event)
    return mco_event


def execute_mco_meter_replacement(
    request: HttpRequest,
    *,
    consumer_id: str,
    mco_date: str,
    old_final_reading: float,
    new_meter_number: str,
    new_initial_reading: float,
    remarks: str = "Defective / Routine MCO replacement",
) -> Dict[str, Any]:
    consumer = _get_rms_consumer_dict(request, consumer_id)
    if not new_meter_number.strip():
        raise ValueError("New meter serial number is required.")
    old_meter = consumer["meter_number"]

    _update_rms_consumer_fields(
        request,
        consumer_id,
        meter_number=new_meter_number.strip(),
        current_reading=float(new_initial_reading),
    )
    if storage.get_storage_mode(request) == storage.DB_MODE:
        PrepaidConsumerRecord.objects.filter(consumer_id=consumer_id).update(
            last_reading=float(new_initial_reading)
        )
        SolarConsumerRecord.objects.filter(consumer_id=consumer_id).update(
            meter_number=new_meter_number.strip()
        )
    else:
        state = storage._get_session_state(request)
        if consumer_id in state["prepaid_consumers"]:
            state["prepaid_consumers"][consumer_id]["last_reading"] = float(new_initial_reading)
        if consumer_id in state["solar_consumers"]:
            state["solar_consumers"][consumer_id]["meter_number"] = new_meter_number.strip()
        storage._save_session_state(request, state)

    mco_event = {
        "mco_id": _new_mco_id(),
        "consumer_id": consumer_id,
        "mco_type": "METER_REPLACEMENT",
        "mco_date": mco_date,
        "old_meter_number": old_meter,
        "old_final_reading": float(old_final_reading),
        "arrear_at_mco": float(consumer["arrear_balance"]),
        "security_deposit": float(consumer["security_deposit"]),
        "new_meter_number": new_meter_number.strip(),
        "new_initial_reading": float(new_initial_reading),
        "remarks": remarks,
        "details": {},
    }
    _record_mco_event(request, mco_event)
    return mco_event
