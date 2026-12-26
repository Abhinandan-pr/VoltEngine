"""Dual-mode storage (Session-only vs Database) and read-only Neon Grid Directory service."""

from __future__ import annotations

import math
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.db import OperationalError, ProgrammingError
from django.db.models import Q
from django.http import HttpRequest

from billing.simulator_engines import (
    DEFAULT_TARIFF_CATEGORIES,
    DPSEngine,
    NEON_CATEGORY_TO_TARIFF,
    compute_migration_opening,
    compute_prepaid_daily_dcc,
    compute_prepaid_monthly_settlement,
)
from billing.solar_daily import ACTIVE_READING_STATUSES, SolarDailyAccountingEngine
from billing.solar_monthly import SolarMonthlySettlementEngine
from models.solar import (
    SolarConsumer,
    SolarDailyBill,
    SolarDailyEnergyRecord,
    SolarEnergyLedgerEntry,
)
from rms import services as db_services
from rms.models import (
    GridCircle,
    GridConsumer,
    GridDTR,
    GridDistrict,
    GridFeeder,
    GridSubstation,
    PrepaidConsumerRecord,
    PrepaidSettlementRecord,
    RMSConsumerAccount,
    SolarConsumerRecord,
    SolarMonthlySettlementModel,
    TariffCategory,
)


SESSION_MODE = "session"
DB_MODE = "db"


def get_storage_mode(request: HttpRequest) -> str:
    mode = request.session.get("storage_mode")
    if mode in (SESSION_MODE, DB_MODE):
        return mode
    return getattr(settings, "VOLTENGINE_DEFAULT_STORAGE_MODE", SESSION_MODE)


def set_storage_mode(request: HttpRequest, mode: str) -> str:
    clean = SESSION_MODE if mode == SESSION_MODE else DB_MODE
    request.session["storage_mode"] = clean
    request.session.modified = True
    return clean


def _empty_session_state() -> Dict[str, Any]:
    return {
        "tariffs": {
            k: {**v, "slabs": [dict(s) for s in v["slabs"]]}
            for k, v in DEFAULT_TARIFF_CATEGORIES.items()
        },
        "solar_consumers": {},
        "solar_energy_records": {},
        "solar_ledger_entries": {},
        "solar_daily_bills": {},
        "solar_settlements": {},
        "prepaid_consumers": {},
        "prepaid_readings": {},
        "prepaid_ledger": {},
        "prepaid_settlements": {},
    }


def _get_session_state(request: HttpRequest) -> Dict[str, Any]:
    state = request.session.get("rms_state")
    if not isinstance(state, dict) or "solar_consumers" not in state:
        state = _empty_session_state()
        request.session["rms_state"] = state
    # Ensure newly added default tariffs exist in older sessions
    for k, v in DEFAULT_TARIFF_CATEGORIES.items():
        if k not in state["tariffs"]:
            state["tariffs"][k] = {**v, "slabs": [dict(s) for s in v["slabs"]]}
    return state


def _save_session_state(request: HttpRequest, state: Dict[str, Any]) -> None:
    request.session["rms_state"] = state
    request.session.modified = True


def _obj(data: Dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(**data)


# =====================================================================
# NEON POSTGRESQL READ-ONLY GRID DIRECTORY (99,060 CONSUMERS)
# =====================================================================


def get_grid_directory(
    *,
    query: str = "",
    circle_id: str = "",
    district_id: str = "",
    category: str = "",
    page: int = 1,
    page_size: int = 25,
) -> Dict[str, Any]:
    """Query existing Neon PostgreSQL grid hierarchy & consumers safely (read-only)."""
    try:
        circles = list(GridCircle.objects.all().values("id", "name"))
        districts_qs = GridDistrict.objects.all()
        if circle_id.isdigit():
            districts_qs = districts_qs.filter(circle_id=int(circle_id))
        districts = list(districts_qs.values("id", "name", "circle_id"))

        consumers_qs = GridConsumer.objects.select_related(
            "dtr__feeder__substation__district__circle"
        )
        if query.strip():
            q = query.strip()
            consumers_qs = consumers_qs.filter(
                Q(consumer_no__icontains=q) | Q(name__icontains=q)
            )
        if circle_id.isdigit():
            consumers_qs = consumers_qs.filter(
                dtr__feeder__substation__district__circle_id=int(circle_id)
            )
        if district_id.isdigit():
            consumers_qs = consumers_qs.filter(
                dtr__feeder__substation__district_id=int(district_id)
            )
        if category.strip():
            consumers_qs = consumers_qs.filter(category=category.strip())

        total_matches = consumers_qs.count()
        page = max(1, page)
        offset = (page - 1) * page_size
        rows = []
        for c in consumers_qs[offset : offset + page_size]:
            dtr = c.dtr
            feeder = dtr.feeder
            sub = feeder.substation
            dist = sub.district
            circ = dist.circle
            rows.append(
                {
                    "consumer_no": c.consumer_no,
                    "name": c.name,
                    "category": c.category,
                    "mapped_tariff": NEON_CATEGORY_TO_TARIFF.get(c.category, "DS-II"),
                    "load_kw": c.load_kw,
                    "dtr_name": dtr.name,
                    "dtr_capacity_kva": dtr.capacity_kva,
                    "feeder_name": feeder.name,
                    "substation_name": sub.name,
                    "district_name": dist.name,
                    "circle_name": circ.name,
                }
            )

        summary = {
            "circles": len(circles),
            "districts": GridDistrict.objects.count(),
            "substations": GridSubstation.objects.count(),
            "feeders": GridFeeder.objects.count(),
            "dtrs": GridDTR.objects.count(),
            "consumers": GridConsumer.objects.count(),
        }
        total_pages = max(1, math.ceil(total_matches / page_size))
        return {
            "connected": True,
            "summary": summary,
            "circles": circles,
            "districts": districts,
            "rows": rows,
            "total_matches": total_matches,
            "page": page,
            "total_pages": total_pages,
            "has_prev": page > 1,
            "has_next": page < total_pages,
        }
    except (OperationalError, ProgrammingError) as exc:
        return {
            "connected": False,
            "error": str(exc),
            "summary": {},
            "circles": [],
            "districts": [],
            "rows": [],
            "total_matches": 0,
            "page": 1,
            "total_pages": 1,
            "has_prev": False,
            "has_next": False,
        }


def fetch_grid_consumer_details(consumer_no: str) -> Dict[str, Any]:
    try:
        c = GridConsumer.objects.select_related(
            "dtr__feeder__substation__district__circle"
        ).get(consumer_no=consumer_no.strip())
    except (GridConsumer.DoesNotExist, OperationalError, ProgrammingError) as exc:
        raise ValueError(f"Grid consumer '{consumer_no}' not found or Neon DB unavailable.") from exc

    dtr = c.dtr
    feeder = dtr.feeder
    sub = feeder.substation
    dist = sub.district
    circ = dist.circle
    return {
        "consumer_no": c.consumer_no,
        "name": c.name,
        "category": c.category,
        "mapped_tariff": NEON_CATEGORY_TO_TARIFF.get(c.category, "DS-II"),
        "load_kw": c.load_kw,
        "address": f"{dist.name}, {circ.name} (Feeder: {feeder.name})",
        "dtr_name": dtr.name,
    }


# =====================================================================
# UNIFIED STORAGE FACADE (SESSION MODE vs DB MODE)
# =====================================================================


def list_tariffs(request: HttpRequest) -> List[Dict[str, Any]]:
    if get_storage_mode(request) == SESSION_MODE:
        state = _get_session_state(request)
        return sorted(state["tariffs"].values(), key=lambda t: t["cat_id"])
    db_services.ensure_default_tariffs()
    return [t.as_dict() for t in TariffCategory.objects.all()]


def get_overview_data(request: HttpRequest) -> Dict[str, Any]:
    tariffs = list_tariffs(request)
    if get_storage_mode(request) == SESSION_MODE:
        state = _get_session_state(request)
        solar_list = list(reversed(list(state["solar_consumers"].values())))
        prepaid_list = list(reversed(list(state["prepaid_consumers"].values())))
    else:
        solar_list = [
            {
                "consumer_id": c.consumer_id,
                "meter_number": c.meter_number,
                "tariff_category": c.tariff_category,
                "solar_capacity_kw": c.solar_capacity_kw,
                "billing_cycle": c.billing_cycle,
                "energy_credit_balance_kwh": c.energy_credit_balance_kwh,
            }
            for c in SolarConsumerRecord.objects.all()
        ]
        prepaid_list = [
            {
                "consumer_id": c.consumer_id,
                "name": c.name,
                "category_id": c.category_id,
                "load_kw": c.load_kw,
                "current_billing_month": c.current_billing_month,
                "wallet_balance": c.wallet_balance,
                "status": c.status,
            }
            for c in PrepaidConsumerRecord.objects.all()
        ]

    return {
        "solar_count": len(solar_list),
        "prepaid_count": len(prepaid_list),
        "tariff_count": len(tariffs),
        "total_solar_credit": round(sum(c["energy_credit_balance_kwh"] for c in solar_list), 2),
        "total_prepaid_wallet": round(sum(c["wallet_balance"] for c in prepaid_list), 2),
        "recent_solar": solar_list[:5],
        "recent_prepaid": prepaid_list[:5],
    }


def seed_demo(request: HttpRequest) -> Dict[str, int]:
    if get_storage_mode(request) == DB_MODE:
        return db_services.seed_demo_portfolio()

    state = _get_session_state(request)
    created_solar = 0
    created_prepaid = 0

    if "SOL-100245" not in state["solar_consumers"]:
        create_solar_consumer(
            request,
            consumer_id="SOL-100245",
            meter_number="SM-BIH-5KW-01",
            name="Aarav Sharma",
            address="Boring Road, Patna, Bihar",
            tariff_category="DS-II",
            solar_commissioning_date="2026-01-15",
            billing_cycle="2026-12",
            sanctioned_load_kw=5.0,
            solar_capacity_kw=5.0,
            last_import_cumulative_kwh=1000.0,
            last_export_cumulative_kwh=500.0,
            energy_credit_balance_kwh=0.0,
            meter_register_max_kwh=None,
        )
        for d_str, imp_c, exp_c in (
            ("2026-12-01", 1012.0, 518.0),
            ("2026-12-02", 1027.0, 528.0),
            ("2026-12-03", 1035.0, 542.0),
            ("2026-12-04", 1055.0, 554.0),
        ):
            submit_solar_daily(
                request,
                "SOL-100245",
                reading_date=d_str,
                source_type="CUMULATIVE_DELTA",
                meter_status="OK",
                import_cumulative_kwh=imp_c,
                export_cumulative_kwh=exp_c,
                max_demand_kw=3.4,
            )
        created_solar = 1

    if "PRE-KNO-001" not in state["prepaid_consumers"]:
        migrate_prepaid(
            request,
            old_acc="KNO-001",
            name="Priya Verma",
            address="Kankarbagh, Patna, Bihar",
            category_id="DS-II",
            old_arrear=1200.0,
            security_dep=1000.0,
            load_kw=2.0,
            prev_r=400.0,
            mig_r=450.0,
            mig_date=date(2026, 12, 1),
            dps_principal=1500.0,
            prior_due_date=date(2026, 10, 15),
        )
        recharge_prepaid(request, "PRE-KNO-001", 600.0)
        post_prepaid_dcc(
            request,
            "PRE-KNO-001",
            reading_date="2026-12-02",
            units_normal=3.5,
            units_offpeak=4.0,
            units_peak=2.5,
            max_demand=1.8,
        )
        post_prepaid_dcc(
            request,
            "PRE-KNO-001",
            reading_date="2026-12-03",
            units_normal=4.0,
            units_offpeak=5.0,
            units_peak=3.0,
            max_demand=2.2,
        )
        created_prepaid = 1

    return {"solar_created": created_solar, "prepaid_created": created_prepaid}


# =====================================================================
# SOLARNET 360 OPERATIONS
# =====================================================================


def create_solar_consumer(request: HttpRequest, **data: Any) -> Dict[str, Any]:
    cid = data["consumer_id"].strip()
    if get_storage_mode(request) == DB_MODE:
        if SolarConsumerRecord.objects.filter(consumer_id=cid).exists():
            raise ValueError(f"Solar consumer {cid} already exists.")
        rec = SolarConsumerRecord.objects.create(**{**data, "consumer_id": cid})
        RMSConsumerAccount.objects.get_or_create(
            consumer_id=rec.consumer_id,
            defaults={
                "name": rec.name or rec.consumer_id,
                "address": rec.address or "Patna, Bihar",
                "tariff_category": rec.tariff_category,
                "billing_mode": "PREPAID",
                "consumer_type": "NON_ST",
                "has_solar_net_meter": True,
                "meter_number": rec.meter_number,
                "sanctioned_load_kw": rec.sanctioned_load_kw,
                "solar_capacity_kw": rec.solar_capacity_kw,
                "current_reading": rec.last_import_cumulative_kwh or 0.0,
                "wallet_balance": 500.0,
                "current_billing_month": rec.billing_cycle,
            },
        )
        PrepaidConsumerRecord.objects.get_or_create(
            consumer_id=rec.consumer_id,
            defaults={
                "name": rec.name or rec.consumer_id,
                "address": rec.address or "Patna, Bihar",
                "category_id": rec.tariff_category,
                "wallet_balance": 500.0,
                "arrear_balance": 0.0,
                "load_kw": rec.sanctioned_load_kw,
                "last_reading": rec.last_import_cumulative_kwh or 0.0,
                "current_billing_month": rec.billing_cycle,
            },
        )
        return SolarConsumer(
            consumer_id=rec.consumer_id,
            meter_number=rec.meter_number,
            solar_connection_flag=rec.solar_connection_flag,
            tariff_category=rec.tariff_category,
            solar_commissioning_date=rec.solar_commissioning_date,
            billing_cycle=rec.billing_cycle,
            sanctioned_load_kw=rec.sanctioned_load_kw,
            solar_capacity_kw=rec.solar_capacity_kw,
            last_import_cumulative_kwh=rec.last_import_cumulative_kwh,
            last_export_cumulative_kwh=rec.last_export_cumulative_kwh,
            last_reading_date=rec.last_reading_date,
            energy_credit_balance_kwh=rec.energy_credit_balance_kwh,
            meter_register_max_kwh=rec.meter_register_max_kwh,
            status=rec.status,
            name=rec.name,
            address=rec.address,
        ).as_dict()

    state = _get_session_state(request)
    if cid in state["solar_consumers"]:
        raise ValueError(f"Solar consumer {cid} already exists in session.")
    domain = SolarConsumer(
        consumer_id=cid,
        meter_number=data["meter_number"].strip(),
        solar_connection_flag=True,
        tariff_category=data.get("tariff_category", "DS-II"),
        solar_commissioning_date=data.get("solar_commissioning_date", "2026-01-01"),
        billing_cycle=data.get("billing_cycle", "2026-12"),
        sanctioned_load_kw=float(data.get("sanctioned_load_kw", 5.0)),
        solar_capacity_kw=float(data.get("solar_capacity_kw", 5.0)),
        last_import_cumulative_kwh=data.get("last_import_cumulative_kwh"),
        last_export_cumulative_kwh=data.get("last_export_cumulative_kwh"),
        energy_credit_balance_kwh=float(data.get("energy_credit_balance_kwh", 0.0)),
        meter_register_max_kwh=data.get("meter_register_max_kwh"),
        name=data.get("name", ""),
        address=data.get("address", ""),
    )
    state["solar_consumers"][cid] = domain.as_dict()
    state["solar_energy_records"][cid] = []
    state["solar_ledger_entries"][cid] = []
    state["solar_daily_bills"][cid] = []
    state["solar_settlements"][cid] = []
    state.setdefault("rms_consumers", {})
    if cid not in state["rms_consumers"]:
        state["rms_consumers"][cid] = {
            "consumer_id": cid,
            "name": domain.name or cid,
            "address": domain.address or "Patna, Bihar",
            "tariff_category": domain.tariff_category,
            "billing_mode": "PREPAID",
            "consumer_type": "NON_ST",
            "has_solar_net_meter": True,
            "meter_number": domain.meter_number,
            "sanctioned_load_kw": domain.sanctioned_load_kw,
            "solar_capacity_kw": domain.solar_capacity_kw,
            "current_reading": domain.last_import_cumulative_kwh or 0.0,
            "arrear_balance": 0.0,
            "wallet_balance": 500.0,
            "security_deposit": 0.0,
            "current_billing_month": domain.billing_cycle,
            "six_month_total_units": None,
            "prev_month_units": None,
            "annual_reference_units": None,
            "status": "ACTIVE",
        }
    if cid not in state["prepaid_consumers"]:
        state["prepaid_consumers"][cid] = {
            "consumer_id": cid,
            "name": domain.name or cid,
            "address": domain.address or "Patna, Bihar",
            "category_id": domain.tariff_category,
            "wallet_balance": 500.0,
            "arrear_balance": 0.0,
            "load_kw": domain.sanctioned_load_kw,
            "installment_daily": 0.0,
            "installment_recovery_days": 0,
            "last_reading": domain.last_import_cumulative_kwh or 0.0,
            "current_billing_month": domain.billing_cycle,
            "status": "ACTIVE",
            "negative_days": 0,
            "amendments": [],
            "conversion_details": None,
        }
        state["prepaid_readings"].setdefault(cid, [])
        state["prepaid_ledger"].setdefault(cid, [])
        state["prepaid_settlements"].setdefault(cid, [])
    _save_session_state(request, state)
    return domain.as_dict()


def _build_session_solar_engine(state: Dict[str, Any], cid: str) -> SolarDailyAccountingEngine:
    engine = SolarDailyAccountingEngine()
    engine.energy_records = [
        SolarDailyEnergyRecord(**r) for r in state["solar_energy_records"].get(cid, [])
    ]
    engine.ledger_entries = [
        SolarEnergyLedgerEntry(**e) for e in state["solar_ledger_entries"].get(cid, [])
    ]
    engine.daily_bills = [
        SolarDailyBill(**b) for b in state["solar_daily_bills"].get(cid, [])
    ]
    return engine


def get_solar_workspace(request: HttpRequest, selected_id: Optional[str]) -> Dict[str, Any]:
    tariffs = list_tariffs(request)
    if get_storage_mode(request) == DB_MODE:
        consumers = list(SolarConsumerRecord.objects.all())
        active = (
            SolarConsumerRecord.objects.filter(consumer_id=selected_id).first()
            if selected_id
            else None
        )
        if active is None and consumers:
            active = consumers[0]
        if not active:
            return {"consumers": consumers, "active_consumer": None, "tariffs": tariffs}

        energy_records = [
            {
                "record_id": r.record_id,
                "reading_date": r.reading_date,
                "import_kwh": r.import_kwh,
                "export_kwh": r.export_kwh,
                "net_energy_kwh": r.net_energy_kwh,
                "reading_status": r.reading_status,
                "source_type": r.source_type,
            }
            for r in active.energy_records.all()
        ]
        ledger_entries = [
            {
                "transaction_id": e.transaction_id,
                "transaction_date": e.transaction_date,
                "opening_credit": e.opening_credit,
                "credit_adjustment": e.credit_adjustment,
                "billable_import_kwh": e.billable_import_kwh,
                "closing_credit": e.closing_credit,
                "billing_period": e.billing_period,
                "transaction_status": e.transaction_status,
                "source_reading_id": e.source_reading_id,
            }
            for e in active.ledger_entries.all()
        ]
        daily_bills = [
            {
                "reading_date": b.reading_date,
                "daily_net_kwh": b.daily_net_kwh,
                "billable_import_kwh": b.billable_import_kwh,
                "provisional_payable_energy_only": b.provisional_payable_energy_only,
                "provisional_fixed_charge_memo": b.provisional_fixed_charge_memo,
                "provisional_duty_memo": b.provisional_duty_memo,
                "provisional_total_estimated": b.provisional_total_estimated,
                "underperformance_alert": b.underperformance_alert,
            }
            for b in active.daily_bills.all()
        ]
        settlements = [
            {"billing_period": s.billing_period, "payload": s.payload}
            for s in active.settlements.all()
        ]
        active_dict = db_services._to_domain_solar_consumer(active).as_dict()
        consumers_list = [db_services._to_domain_solar_consumer(c).as_dict() for c in consumers]
    else:
        state = _get_session_state(request)
        consumers_list = list(reversed(list(state["solar_consumers"].values())))
        active_dict = (
            state["solar_consumers"].get(selected_id)
            if selected_id
            else (consumers_list[0] if consumers_list else None)
        )
        if not active_dict:
            return {"consumers": consumers_list, "active_consumer": None, "tariffs": tariffs}
        cid = active_dict["consumer_id"]
        energy_records = list(state["solar_energy_records"].get(cid, []))
        ledger_entries = list(state["solar_ledger_entries"].get(cid, []))
        daily_bills = list(state["solar_daily_bills"].get(cid, []))
        settlements = list(reversed(state["solar_settlements"].get(cid, [])))

    month_verified = [
        r
        for r in energy_records
        if r["reading_date"].startswith(active_dict["billing_cycle"])
        and r["reading_status"] in ACTIVE_READING_STATUSES
    ]
    mtd_import = round(sum(r["import_kwh"] or 0.0 for r in month_verified), 2)
    mtd_export = round(sum(r["export_kwh"] or 0.0 for r in month_verified), 2)
    mtd_net = round(mtd_import - mtd_export, 2)
    latest_status = energy_records[-1]["reading_status"] if energy_records else "NO_READINGS"
    latest_alert = daily_bills[-1]["underperformance_alert"] if daily_bills else None

    chart_labels = [r["reading_date"] for r in month_verified]
    verified_ledger = [
        e
        for e in ledger_entries
        if e["billing_period"] == active_dict["billing_cycle"]
        and e["transaction_status"] in {"POSTED", "REPLACEMENT"}
    ]
    chart_credits = (
        [e["closing_credit"] for e in verified_ledger[-len(chart_labels) :]]
        if chart_labels
        else []
    )
    active_dates = [
        r["reading_date"] for r in energy_records if r["reading_status"] in ACTIVE_READING_STATUSES
    ]

    return {
        "consumers": consumers_list,
        "active_consumer": active_dict,
        "tariffs": tariffs,
        "energy_records": list(reversed(energy_records)),
        "ledger_entries": list(reversed(ledger_entries)),
        "daily_bills": list(reversed(daily_bills)),
        "settlements": settlements,
        "mtd_import": mtd_import,
        "mtd_export": mtd_export,
        "mtd_net": mtd_net,
        "mtd_net_abs": abs(mtd_net),
        "latest_status": latest_status,
        "latest_alert": latest_alert,
        "active_dates": active_dates,
        "chart_data": {
            "labels": chart_labels,
            "imports": [r["import_kwh"] or 0.0 for r in month_verified],
            "exports": [r["export_kwh"] or 0.0 for r in month_verified],
            "credits": chart_credits,
        },
    }


def submit_solar_daily(
    request: HttpRequest,
    consumer_id: str,
    **kwargs: Any,
) -> Dict[str, Any]:
    if get_storage_mode(request) == DB_MODE:
        return db_services.submit_solar_daily_reading(consumer_id, **kwargs)

    state = _get_session_state(request)
    c_dict = state["solar_consumers"].get(consumer_id)
    if not c_dict:
        raise ValueError(f"Solar consumer {consumer_id} not found in session.")
    domain = SolarConsumer(**c_dict)
    tariff = state["tariffs"][domain.tariff_category]
    engine = _build_session_solar_engine(state, consumer_id)

    result = engine.process_daily_reading(consumer=domain, tariff=tariff, **kwargs)
    state["solar_consumers"][consumer_id] = domain.as_dict()
    state["solar_energy_records"][consumer_id] = [r.as_dict() for r in engine.energy_records]
    state["solar_ledger_entries"][consumer_id] = [e.as_dict() for e in engine.ledger_entries]
    state["solar_daily_bills"][consumer_id] = [b.as_dict() for b in engine.daily_bills]
    _save_session_state(request, state)
    return result


def correct_solar_daily(
    request: HttpRequest,
    consumer_id: str,
    **kwargs: Any,
) -> Dict[str, Any]:
    if get_storage_mode(request) == DB_MODE:
        return db_services.correct_solar_reading_db(consumer_id, **kwargs)

    state = _get_session_state(request)
    c_dict = state["solar_consumers"].get(consumer_id)
    if not c_dict:
        raise ValueError(f"Solar consumer {consumer_id} not found in session.")
    domain = SolarConsumer(**c_dict)
    tariff = state["tariffs"][domain.tariff_category]
    engine = _build_session_solar_engine(state, consumer_id)

    corr = engine.correct_daily_reading(consumer=domain, tariff=tariff, **kwargs)
    state["solar_consumers"][consumer_id] = domain.as_dict()
    state["solar_energy_records"][consumer_id] = [r.as_dict() for r in engine.energy_records]
    state["solar_ledger_entries"][consumer_id] = [e.as_dict() for e in engine.ledger_entries]
    state["solar_daily_bills"][consumer_id] = [b.as_dict() for b in engine.daily_bills]
    _save_session_state(request, state)
    return corr


def settle_solar_month(
    request: HttpRequest,
    consumer_id: str,
    *,
    recorded_max_demand_kw: float = 0.0,
    is_demand_tariff: bool = False,
) -> Dict[str, Any]:
    if get_storage_mode(request) == DB_MODE:
        return db_services.settle_solar_month_db(
            consumer_id,
            recorded_max_demand_kw=recorded_max_demand_kw,
            is_demand_tariff=is_demand_tariff,
        )

    state = _get_session_state(request)
    c_dict = state["solar_consumers"].get(consumer_id)
    if not c_dict:
        raise ValueError(f"Solar consumer {consumer_id} not found in session.")
    domain = SolarConsumer(**c_dict)
    existing = state["solar_settlements"].get(consumer_id, [])
    if any(s["billing_period"] == domain.billing_cycle for s in existing):
        raise ValueError(f"Settlement for {domain.billing_cycle} is already posted.")

    tariff = state["tariffs"][domain.tariff_category]
    engine = _build_session_solar_engine(state, consumer_id)
    settlement = SolarMonthlySettlementEngine().settle(
        consumer=domain,
        tariff=tariff,
        billing_period=domain.billing_cycle,
        energy_records=engine.energy_records,
        ledger_entries=engine.ledger_entries,
        daily_bills=engine.daily_bills,
        recorded_max_demand_kw=recorded_max_demand_kw,
        is_demand_tariff=is_demand_tariff,
    )
    state["solar_consumers"][consumer_id] = domain.as_dict()
    state["solar_settlements"][consumer_id].append(
        {"billing_period": settlement["billing_period"], "payload": settlement}
    )
    _save_session_state(request, state)
    return settlement


def get_solar_pdf_inputs(
    request: HttpRequest, consumer_id: str, billing_period: str
) -> Optional[tuple[Any, Dict[str, Any]]]:
    if get_storage_mode(request) == DB_MODE:
        c = SolarConsumerRecord.objects.filter(consumer_id=consumer_id).first()
        if not c:
            return None
        s = SolarMonthlySettlementModel.objects.filter(
            consumer=c, billing_period=billing_period
        ).first()
        return (c, s.payload) if s else None

    state = _get_session_state(request)
    c_dict = state["solar_consumers"].get(consumer_id)
    if not c_dict:
        return None
    s = next(
        (
            item
            for item in state["solar_settlements"].get(consumer_id, [])
            if item["billing_period"] == billing_period
        ),
        None,
    )
    return (_obj(c_dict), s["payload"]) if s else None


# =====================================================================
# PREPAID SIMULATOR OPERATIONS
# =====================================================================


def get_prepaid_workspace(request: HttpRequest, selected_id: Optional[str]) -> Dict[str, Any]:
    tariffs = list_tariffs(request)
    if get_storage_mode(request) == DB_MODE:
        consumers = list(PrepaidConsumerRecord.objects.all())
        active = (
            PrepaidConsumerRecord.objects.filter(consumer_id=selected_id).first()
            if selected_id
            else None
        )
        if active is None and consumers:
            active = consumers[0]
        if not active:
            return {"consumers": consumers, "active_consumer": None, "tariffs": tariffs}
        readings = [
            {
                "reading_date": r.reading_date,
                "units_normal": r.units_normal,
                "units_offpeak": r.units_offpeak,
                "units_peak": r.units_peak,
                "total_units": r.total_units,
                "tod_adj": r.tod_adj,
                "total_deducted": r.total_deducted,
                "wallet_after": r.wallet_after,
                "remarks": r.remarks,
            }
            for r in active.readings.all()
        ]
        ledger = [
            {
                "entry_date": l.entry_date,
                "description": l.description,
                "entry_type": l.entry_type,
                "amount": l.amount,
                "running_balance": l.running_balance,
            }
            for l in active.ledger_entries.all()
        ]
        settlements = [
            {"month": s.month, "payload": s.payload} for s in active.settlements.all()
        ]
        return {
            "consumers": consumers,
            "active_consumer": active,
            "tariffs": tariffs,
            "readings": list(reversed(readings)),
            "ledger_entries": list(reversed(ledger)),
            "settlements": settlements,
            "chart_data": {
                "labels": [r["reading_date"] for r in readings],
                "normal": [r["units_normal"] for r in readings],
                "offpeak": [r["units_offpeak"] for r in readings],
                "peak": [r["units_peak"] for r in readings],
                "wallet": [r["wallet_after"] for r in readings],
            },
        }

    state = _get_session_state(request)
    consumers = [_obj(c) for c in reversed(list(state["prepaid_consumers"].values()))]
    active_dict = (
        state["prepaid_consumers"].get(selected_id)
        if selected_id
        else (list(state["prepaid_consumers"].values())[-1] if state["prepaid_consumers"] else None)
    )
    if not active_dict:
        return {"consumers": consumers, "active_consumer": None, "tariffs": tariffs}

    cid = active_dict["consumer_id"]
    readings = list(state["prepaid_readings"].get(cid, []))
    ledger = list(state["prepaid_ledger"].get(cid, []))
    settlements = list(reversed(state["prepaid_settlements"].get(cid, [])))
    return {
        "consumers": consumers,
        "active_consumer": _obj(active_dict),
        "tariffs": tariffs,
        "readings": list(reversed(readings)),
        "ledger_entries": list(reversed(ledger)),
        "settlements": settlements,
        "chart_data": {
            "labels": [r["reading_date"] for r in readings],
            "normal": [r["units_normal"] for r in readings],
            "offpeak": [r["units_offpeak"] for r in readings],
            "peak": [r["units_peak"] for r in readings],
            "wallet": [r["wallet_after"] for r in readings],
        },
    }


def list_prepaid_consumers_simple(request: HttpRequest) -> List[Any]:
    if get_storage_mode(request) == DB_MODE:
        return list(PrepaidConsumerRecord.objects.all())
    state = _get_session_state(request)
    return [_obj(c) for c in state["prepaid_consumers"].values()]


def migrate_prepaid(request: HttpRequest, **kwargs: Any) -> str:
    if get_storage_mode(request) == DB_MODE:
        rec = db_services.migrate_postpaid_consumer(**kwargs)
        return rec.consumer_id

    state = _get_session_state(request)
    old_acc = kwargs["old_acc"].strip()
    cid = f"PRE-{old_acc}"
    if cid in state["prepaid_consumers"]:
        raise ValueError(f"Consumer {cid} already exists in session.")

    dps_principal = float(kwargs.get("dps_principal", 0.0))
    prior_due_date = kwargs.get("prior_due_date")
    mig_date = kwargs["mig_date"]
    dps_amt = (
        DPSEngine.calculate(dps_principal, prior_due_date, mig_date)["dps"]
        if dps_principal > 0 and prior_due_date is not None
        else 0.0
    )
    tariff = state["tariffs"][kwargs["category_id"]]
    mig = compute_migration_opening(
        old_acc=old_acc,
        old_arrear=float(kwargs.get("old_arrear", 0.0)) + dps_principal + dps_amt,
        security_dep=float(kwargs.get("security_dep", 0.0)),
        load=float(kwargs.get("load_kw", 2.0)),
        prev_r=float(kwargs.get("prev_r", 0.0)),
        mig_r=float(kwargs.get("mig_r", 0.0)),
        mig_date=mig_date,
        tariff=tariff,
        recovery_days=int(kwargs.get("recovery_days", 365)),
    )
    mig["pdf_details"]["dps"] = dps_amt

    state["prepaid_consumers"][cid] = {
        "consumer_id": cid,
        "name": kwargs.get("name", "Consumer"),
        "address": kwargs.get("address", "Patna, Bihar"),
        "category_id": kwargs["category_id"],
        "wallet_balance": mig["new_wallet"],
        "arrear_balance": mig["new_arrear"],
        "load_kw": float(kwargs.get("load_kw", 2.0)),
        "installment_daily": mig["installment"]["daily"],
        "installment_recovery_days": mig["installment"]["recovery_days"],
        "last_reading": float(kwargs.get("mig_r", 0.0)),
        "current_billing_month": mig["start_month"],
        "status": "ACTIVE",
        "negative_days": 0,
        "amendments": [],
        "conversion_details": mig["pdf_details"],
    }
    ledger = [
        {
            "entry_date": str(mig_date),
            "description": f"Legacy Unbilled Conv. ({mig['unbilled_units']} units - Flat Rate)",
            "amount": -mig["total_unbilled"],
            "entry_type": "INFO",
            "running_balance": mig["new_wallet"],
        }
    ]
    if mig["new_wallet"] > 0:
        ledger.append(
            {
                "entry_date": str(mig_date),
                "description": "Opening Balance (Sec Dep Adj)",
                "amount": mig["new_wallet"],
                "entry_type": "CREDIT",
                "running_balance": mig["new_wallet"],
            }
        )
    state["prepaid_readings"][cid] = []
    state["prepaid_ledger"][cid] = ledger
    state["prepaid_settlements"][cid] = []
    _save_session_state(request, state)
    return cid


def post_prepaid_dcc(request: HttpRequest, consumer_id: str, **kwargs: Any) -> Dict[str, Any]:
    if get_storage_mode(request) == DB_MODE:
        return db_services.post_prepaid_daily_dcc(consumer_id, **kwargs)

    state = _get_session_state(request)
    c_dict = state["prepaid_consumers"].get(consumer_id)
    if not c_dict:
        raise ValueError(f"Prepaid consumer {consumer_id} not found in session.")
    c_obj = _obj(c_dict)
    tariff = state["tariffs"][c_obj.category_id]
    out = compute_prepaid_daily_dcc(
        consumer=c_obj,
        tariff=tariff,
        units_normal=kwargs["units_normal"],
        units_offpeak=kwargs["units_offpeak"],
        units_peak=kwargs["units_peak"],
        max_demand=kwargs["max_demand"],
        date_val=kwargs["reading_date"],
        is_non_com=kwargs.get("is_non_com", False),
    )
    if "error" in out:
        raise ValueError(out["error"])

    c_dict["wallet_balance"] = c_obj.wallet_balance
    c_dict["arrear_balance"] = c_obj.arrear_balance
    c_dict["last_reading"] = c_obj.last_reading
    c_dict["negative_days"] = c_obj.negative_days
    c_dict["status"] = c_obj.status
    if out["new_amendments"]:
        c_dict["amendments"].extend(out["new_amendments"])

    log = out["log_entry"]
    state["prepaid_readings"][consumer_id].append(
        {
            "reading_date": log["Date"],
            "units_normal": log["Norm (U)"],
            "units_offpeak": log["Off-Pk (U)"],
            "units_peak": log["Peak (U)"],
            "total_units": log["Total Units"],
            "base_ec": log["Base EC"],
            "tod_adj": log["ToD Adj"],
            "net_ec": log["Net EC"],
            "fc": log["FC"],
            "duty": log["Duty"],
            "excess_md": log["Excess MD"],
            "inst": log["Inst"],
            "total_deducted": log["Total Deducted"],
            "wallet_after": log["Wallet"],
            "remarks": log["Remarks"],
        }
    )
    state["prepaid_ledger"][consumer_id].append(
        {
            "entry_date": log["Date"],
            "description": out["ledger_desc"],
            "amount": -out["total_deduction"],
            "entry_type": "DEBIT",
            "running_balance": c_obj.wallet_balance,
        }
    )
    _save_session_state(request, state)
    return log


def recharge_prepaid(request: HttpRequest, consumer_id: str, amount: float) -> float:
    if get_storage_mode(request) == DB_MODE:
        return db_services.process_prepaid_recharge(consumer_id, amount)

    amount = float(amount)
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Recharge amount must be a positive finite number.")
    state = _get_session_state(request)
    c_dict = state["prepaid_consumers"].get(consumer_id)
    if not c_dict:
        raise ValueError(f"Prepaid consumer {consumer_id} not found in session.")
    c_dict["wallet_balance"] += amount
    remarks = "Wallet Recharge"
    if c_dict["wallet_balance"] >= 0 and c_dict["status"] == "DISCONNECTED":
        c_dict["status"] = "ACTIVE"
        c_dict["negative_days"] = 0
        remarks += " (Auto-Reconnected)"
        c_dict["amendments"].append(
            {
                "Date": datetime.now().strftime("%Y-%m-%d"),
                "Type": "Status",
                "Details": "DISCONNECTED -> ACTIVE",
            }
        )
    elif c_dict["wallet_balance"] >= 0 and c_dict["negative_days"] > 0:
        c_dict["negative_days"] = 0
        remarks += " (Warning Reset)"
    state["prepaid_ledger"][consumer_id].append(
        {
            "entry_date": str(date.today()),
            "description": remarks,
            "amount": amount,
            "entry_type": "CREDIT",
            "running_balance": c_dict["wallet_balance"],
        }
    )
    _save_session_state(request, state)
    return c_dict["wallet_balance"]


def pay_prepaid_arrear(
    request: HttpRequest, consumer_id: str, amount: float, recovery_days: int
) -> float:
    if get_storage_mode(request) == DB_MODE:
        return db_services.process_prepaid_arrear_payment(consumer_id, amount, recovery_days)

    amount = float(amount)
    recovery_days = int(recovery_days)
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Arrear payment must be a positive finite number.")
    if recovery_days <= 0:
        raise ValueError("Recovery period must be at least one day.")
    state = _get_session_state(request)
    c_dict = state["prepaid_consumers"].get(consumer_id)
    if not c_dict:
        raise ValueError(f"Prepaid consumer {consumer_id} not found in session.")
    if c_dict["arrear_balance"] <= 0:
        raise ValueError("There is no outstanding arrear to pay.")
    paid = min(amount, c_dict["arrear_balance"])
    c_dict["arrear_balance"] -= paid
    if c_dict["arrear_balance"] > 0:
        c_dict["installment_daily"] = round(c_dict["arrear_balance"] / recovery_days, 2)
        c_dict["installment_recovery_days"] = recovery_days
    else:
        c_dict["installment_daily"] = 0.0
        c_dict["installment_recovery_days"] = 0
    state["prepaid_ledger"][consumer_id].append(
        {
            "entry_date": str(date.today()),
            "description": "Arrear Payment Received",
            "amount": 0.0,
            "entry_type": "INFO",
            "running_balance": c_dict["wallet_balance"],
        }
    )
    _save_session_state(request, state)
    return paid


def settle_prepaid_month(request: HttpRequest, consumer_id: str) -> Dict[str, Any]:
    if get_storage_mode(request) == DB_MODE:
        return db_services.settle_prepaid_month(consumer_id)

    state = _get_session_state(request)
    c_dict = state["prepaid_consumers"].get(consumer_id)
    if not c_dict:
        raise ValueError(f"Prepaid consumer {consumer_id} not found in session.")
    c_obj = _obj(c_dict)
    month_str = c_obj.current_billing_month
    if any(s["month"] == month_str for s in state["prepaid_settlements"].get(consumer_id, [])):
        raise ValueError(f"Settlement for {month_str} already posted.")

    tariff = state["tariffs"][c_obj.category_id]
    logs = [
        {
            "Total Units": r["total_units"],
            "Norm (U)": r["units_normal"],
            "Off-Pk (U)": r["units_offpeak"],
            "Peak (U)": r["units_peak"],
            "ToD Adj": r["tod_adj"],
            "Inst": r["inst"],
            "Net EC": r["net_ec"],
            "FC": r["fc"],
            "Duty": r["duty"],
        }
        for r in state["prepaid_readings"].get(consumer_id, [])
        if r["reading_date"].startswith(month_str)
    ]
    res = compute_prepaid_monthly_settlement(c_obj, tariff, logs)
    c_dict["wallet_balance"] = c_obj.wallet_balance
    c_dict["current_billing_month"] = c_obj.current_billing_month

    adj = res["adjustment"]
    if adj != 0:
        state["prepaid_ledger"][consumer_id].append(
            {
                "entry_date": str(date.today()),
                "description": f"Monthly True-Up Adj ({month_str})",
                "amount": -adj,
                "entry_type": "DEBIT" if adj > 0 else "CREDIT",
                "running_balance": c_dict["wallet_balance"],
            }
        )
    state["prepaid_ledger"][consumer_id].append(
        {
            "entry_date": str(date.today()),
            "description": f"INVOICE POSTED: {month_str} | Units: {res['units']} | Total Bill: Rs.{round(res['shadow_bill'], 2)}",
            "amount": 0.0,
            "entry_type": "INVOICE",
            "running_balance": c_dict["wallet_balance"],
        }
    )
    state["prepaid_settlements"][consumer_id].append({"month": month_str, "payload": res})
    _save_session_state(request, state)
    return res


def amend_prepaid_master(
    request: HttpRequest, consumer_id: str, new_load: float, new_cat: str
) -> bool:
    if new_load <= 0:
        raise ValueError("Sanctioned load must be greater than zero.")
    if get_storage_mode(request) == DB_MODE:
        rec = PrepaidConsumerRecord.objects.get(consumer_id=consumer_id)
        if new_load != rec.load_kw or new_cat != rec.category_id:
            am = list(rec.amendments or [])
            am.append(
                {
                    "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    "Type": "Master Data",
                    "Details": f"{rec.load_kw}KW/{rec.category_id} -> {new_load}KW/{new_cat}",
                }
            )
            rec.amendments = am
            rec.load_kw = new_load
            rec.category_id = new_cat
            rec.save()
            return True
        return False

    state = _get_session_state(request)
    c_dict = state["prepaid_consumers"].get(consumer_id)
    if not c_dict:
        raise ValueError(f"Prepaid consumer {consumer_id} not found in session.")
    if new_load != c_dict["load_kw"] or new_cat != c_dict["category_id"]:
        c_dict["amendments"].append(
            {
                "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "Type": "Master Data",
                "Details": f"{c_dict['load_kw']}KW/{c_dict['category_id']} -> {new_load}KW/{new_cat}",
            }
        )
        c_dict["load_kw"] = new_load
        c_dict["category_id"] = new_cat
        _save_session_state(request, state)
        return True
    return False


def get_prepaid_pdf_inputs(
    request: HttpRequest, consumer_id: str, month: Optional[str] = None
) -> Optional[tuple[Any, Any]]:
    if get_storage_mode(request) == DB_MODE:
        c = PrepaidConsumerRecord.objects.filter(consumer_id=consumer_id).first()
        if not c:
            return None
        if month is None:
            return (c, c.conversion_details) if c.conversion_details else None
        s = PrepaidSettlementRecord.objects.filter(consumer=c, month=month).first()
        return (c, s.payload) if s else None

    state = _get_session_state(request)
    c_dict = state["prepaid_consumers"].get(consumer_id)
    if not c_dict:
        return None
    if month is None:
        return (_obj(c_dict), c_dict["conversion_details"]) if c_dict.get("conversion_details") else None
    s = next(
        (
            item
            for item in state["prepaid_settlements"].get(consumer_id, [])
            if item["month"] == month
        ),
        None,
    )
    return (_obj(c_dict), s["payload"]) if s else None
