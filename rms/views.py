"""Views for VoltEngine RMS & SolarNet 360 (Dual Session/DB Mode + Neon Grid Directory)."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict

from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from billing.pdf_generator import PDFGenerator
from billing.simulator_engines import (
    DPSEngine,
    DemandAssessmentEngine,
    LFDHEngine,
    MeterAssessmentEngine,
)
from rms import rms_engine_bridge as rms_bridge
from rms import storage
from rms.models import RMSConsumerAccount


def _parse_date(val: str) -> date:
    return datetime.strptime(val.strip(), "%Y-%m-%d").date()


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or str(val).strip() == "":
        return default
    return float(val)


@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok", "service": "voltengine-rms"})


@require_POST
def toggle_mode(request: HttpRequest) -> HttpResponse:
    target = request.POST.get("mode", storage.SESSION_MODE)
    new_mode = storage.set_storage_mode(request, target)
    label = "Session Mode (Zero DB Writes)" if new_mode == storage.SESSION_MODE else "Database Mode (PostgreSQL / SQLite)"
    messages.info(request, f"Switched storage engine to {label}.")
    return redirect(request.POST.get("next") or reverse("rms:overview"))


@require_GET
def overview(request: HttpRequest) -> HttpResponse:
    rms_bridge.ensure_demo_present(request)
    data = storage.get_overview_data(request)
    rms_consumers = rms_bridge.list_rms_consumers(request)
    return render(
        request,
        "rms/overview.html",
        {
            "nav": "overview",
            **data,
            "rms_total": len(rms_consumers),
            "postpaid_count": sum(1 for c in rms_consumers if c["billing_mode"] == "POSTPAID"),
            "st_count": sum(1 for c in rms_consumers if c["consumer_type"] == "ST"),
        },
    )


@require_POST
def seed_demo(request: HttpRequest) -> HttpResponse:
    res = rms_bridge.seed_full_rms_demo(request)
    if res["solar_created"] or res["prepaid_created"] or res.get("rms_created"):
        messages.success(
            request,
            "Demo RMS portfolio loaded: C-POST-101 (Postpaid Non-ST), C-ST-202 (Postpaid ST), "
            "PRE-KNO-001 (Prepaid), and SOL-100245 (Solar Net-Meter).",
        )
    else:
        messages.info(request, "Demo RMS portfolio is already loaded.")
    return redirect(request.POST.get("next") or reverse("rms:overview"))


# =====================================================================
# UNIFIED RMS CONSUMER MASTER, READING ENTRY & MCO
# =====================================================================


@require_GET
def consumers_master(request: HttpRequest) -> HttpResponse:
    rms_bridge.ensure_demo_present(request)
    billing_mode = request.GET.get("billing_mode", "")
    consumer_type = request.GET.get("consumer_type", "")
    solar_only = request.GET.get("solar_only") == "1"
    consumers = rms_bridge.list_rms_consumers(
        request,
        billing_mode=billing_mode,
        consumer_type=consumer_type,
        solar_only=solar_only,
    )
    return render(
        request,
        "rms/consumers.html",
        {
            "nav": "consumers",
            "consumers": consumers,
            "tariffs": storage.list_tariffs(request),
            "filter_mode": billing_mode,
            "filter_type": consumer_type,
            "filter_solar": solar_only,
        },
    )


@require_POST
def consumer_register(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        s6 = request.POST.get("six_month_total_units", "").strip()
        pm = request.POST.get("prev_month_units", "").strip()
        ann = request.POST.get("annual_reference_units", "").strip()
        rms_bridge.register_rms_consumer(
            request,
            consumer_id=cid,
            name=request.POST.get("name", cid),
            address=request.POST.get("address", "Sector 4, Zone North"),
            tariff_category=request.POST.get("tariff_category", "RES-101"),
            billing_mode=request.POST.get("billing_mode", "POSTPAID"),
            consumer_type=request.POST.get("consumer_type", "NON_ST"),
            has_solar_net_meter=request.POST.get("has_solar_net_meter") == "on",
            meter_number=request.POST.get("meter_number", f"MTR-{cid}"),
            sanctioned_load_kw=_safe_float(request.POST.get("sanctioned_load_kw"), 2.0),
            solar_capacity_kw=_safe_float(request.POST.get("solar_capacity_kw"), 0.0),
            current_reading=_safe_float(request.POST.get("current_reading"), 0.0),
            arrear_balance=_safe_float(request.POST.get("arrear_balance"), 0.0),
            wallet_balance=_safe_float(request.POST.get("wallet_balance"), 0.0),
            security_deposit=_safe_float(request.POST.get("security_deposit"), 0.0),
            current_billing_month=request.POST.get("current_billing_month", "2026-12").strip(),
            six_month_total_units=float(s6) if s6 else None,
            prev_month_units=float(pm) if pm else None,
            annual_reference_units=float(ann) if ann else None,
        )
        messages.success(request, f"Consumer {cid} saved in Consumer Master.")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect("rms:consumers")


@require_POST
def consumer_import_neon(request: HttpRequest) -> HttpResponse:
    cno = request.POST.get("consumer_no", "").strip()
    billing_mode = request.POST.get("billing_mode", "PREPAID")
    has_solar = request.POST.get("has_solar_net_meter") == "on"
    try:
        info = storage.fetch_grid_consumer_details(cno)
        cid = f"SOL-{info['consumer_no']}" if has_solar else info["consumer_no"]
        ctype = "ST" if info["category"] == "Industrial" else "NON_ST"
        rms_bridge.register_rms_consumer(
            request,
            consumer_id=cid,
            name=info["name"],
            address=info["address"],
            tariff_category=info["mapped_tariff"],
            billing_mode=billing_mode,
            consumer_type=ctype,
            has_solar_net_meter=has_solar,
            meter_number=f"SM-{info['consumer_no']}",
            sanctioned_load_kw=float(info["load_kw"]),
            solar_capacity_kw=round(max(1.0, float(info["load_kw"])), 2) if has_solar else 0.0,
            current_reading=1000.0 if has_solar else 0.0,
            wallet_balance=500.0 if billing_mode == "PREPAID" else 0.0,
        )
        messages.success(
            request,
            f"Imported Neon consumer {info['consumer_no']} ({info['name']}) as {cid}.",
        )
        return redirect(f"{reverse('rms:readings')}?consumer={cid}")
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("rms:consumers")


@require_GET
def reading_entry_view(request: HttpRequest) -> HttpResponse:
    rms_bridge.ensure_demo_present(request)
    consumers = rms_bridge.list_rms_consumers(request)
    selected_id = request.GET.get("consumer")
    active = next((c for c in consumers if c["consumer_id"] == selected_id), None)
    if active is None and consumers:
        active = consumers[0]

    context: Dict[str, Any] = {
        "nav": "readings",
        "consumers": consumers,
        "active": active,
        "today_str": date.today().isoformat(),
    }
    if active:
        cid = active["consumer_id"]
        context["postpaid_bills"] = rms_bridge.list_postpaid_bills(request, cid)
        if active["billing_mode"] == "PREPAID":
            pw = storage.get_prepaid_workspace(request, cid)
            context["prepaid_readings"] = pw.get("readings", [])
        if active["has_solar_net_meter"]:
            sw = storage.get_solar_workspace(request, cid)
            context["solar_records"] = sw.get("energy_records", [])
            context["solar_bills"] = sw.get("daily_bills", [])
    return render(request, "rms/readings.html", context)


@require_POST
def reading_entry_submit(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        s6 = request.POST.get("six_month_total_units", "").strip()
        pm = request.POST.get("prev_month_units", "").strip()
        ann = request.POST.get("annual_reference_units", "").strip()
        curr_r = request.POST.get("current_reading", "").strip()
        sol_gen = request.POST.get("solar_generation_kwh", "").strip()

        out = rms_bridge.process_unified_reading(
            request,
            consumer_id=cid,
            reading_date=request.POST.get("reading_date", date.today().isoformat()),
            billing_days=int(_safe_float(request.POST.get("billing_days"), 1)),
            reading_available=request.POST.get("reading_available", "yes") == "yes",
            meter_status=request.POST.get("meter_status", "OK"),
            entry_mode=request.POST.get("entry_mode", "CUMULATIVE"),
            current_reading=float(curr_r) if curr_r else None,
            units_normal=_safe_float(request.POST.get("units_normal"), 0.0),
            units_offpeak=_safe_float(request.POST.get("units_offpeak"), 0.0),
            units_peak=_safe_float(request.POST.get("units_peak"), 0.0),
            max_demand_kw=_safe_float(request.POST.get("max_demand_kw"), 0.0),
            six_month_total_units=float(s6) if s6 else None,
            prev_month_units=float(pm) if pm else None,
            annual_reference_units=float(ann) if ann else None,
            solar_source_type=request.POST.get("solar_source_type", "INTERVAL"),
            daily_import_kwh=_safe_float(request.POST.get("daily_import_kwh"), 0.0),
            daily_export_kwh=_safe_float(request.POST.get("daily_export_kwh"), 0.0),
            import_cumulative_kwh=_safe_float(request.POST.get("import_cumulative_kwh"), 0.0),
            export_cumulative_kwh=_safe_float(request.POST.get("export_cumulative_kwh"), 0.0),
            solar_generation_kwh=float(sol_gen) if sol_gen and float(sol_gen) > 0 else None,
        )
        flow = out["flow"]
        if flow == "POSTPAID":
            b = out["bill"]
            messages.success(
                request,
                f"Postpaid bill posted ({b['assessment_tier']}): {b['units_billed']} kWh | "
                f"Bill Rs. {b['total_amount']:.2f} (Demand Rs. {b['demand_charge']:.2f})",
            )
        elif flow == "PREPAID_NON_COM":
            l = out["log"]
            messages.warning(
                request,
                f"Prepaid Non-Com processed (reading unavailable, same reading retained): "
                f"Deducted Rs. {l['Total Deducted']:.2f} | Wallet Rs. {l['Wallet']:.2f}",
            )
        elif flow == "PREPAID_DEFECTIVE":
            a = out["assessment"]
            l = out["log"]
            messages.warning(
                request,
                f"Prepaid Defective Assessed ({a['tier']}): {a['units']} kWh | "
                f"Deducted Rs. {l['Total Deducted']:.2f} | Wallet Rs. {l['Wallet']:.2f}",
            )
        elif flow == "PREPAID_OK":
            l = out["log"]
            messages.success(
                request,
                f"Prepaid DCC posted: {l['Total Units']} kWh | Deducted Rs. {l['Total Deducted']:.2f} | "
                f"Wallet Rs. {l['Wallet']:.2f}",
            )
        elif flow == "SOLAR_NET_METER":
            if out["status"] == "POSTED":
                b = out["daily_bill"]
                messages.success(
                    request,
                    f"Solar Net-Meter posted: Net {b['daily_net_kwh']:+.2f} kWh | "
                    f"Closing Credit {b['closing_credit_kwh']:.2f} kWh",
                )
            else:
                messages.warning(request, f"Solar MDM status: {out.get('reason') or out['status']}")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:readings')}?consumer={cid}")


@require_GET
def mco_view(request: HttpRequest) -> HttpResponse:
    rms_bridge.ensure_demo_present(request)
    consumers = rms_bridge.list_rms_consumers(request)
    mco_tab = request.GET.get("tab", "p2p")
    selected_id = request.GET.get("consumer")
    active = next((c for c in consumers if c["consumer_id"] == selected_id), None)
    if active is None and consumers:
        active = consumers[0]
    return render(
        request,
        "rms/mco.html",
        {
            "nav": "mco",
            "mco_tab": mco_tab,
            "consumers": consumers,
            "postpaid_consumers": [c for c in consumers if c["billing_mode"] == "POSTPAID"],
            "non_solar_consumers": [c for c in consumers if not c["has_solar_net_meter"]],
            "active": active,
            "mco_events": rms_bridge.list_mco_events(request),
            "today_str": date.today().isoformat(),
        },
    )


@require_POST
def mco_postpaid_to_prepaid(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        mco_date = _parse_date(request.POST.get("mco_date", date.today().isoformat()))
        due_str = request.POST.get("prior_due_date", "").strip()
        evt = rms_bridge.execute_mco_postpaid_to_prepaid(
            request,
            consumer_id=cid,
            mco_date=mco_date,
            old_meter_number=request.POST.get("old_meter_number", "").strip(),
            prev_billed_reading=_safe_float(request.POST.get("prev_billed_reading"), 0.0),
            old_final_reading=_safe_float(request.POST.get("old_final_reading"), 0.0),
            arrear_at_mco=_safe_float(request.POST.get("arrear_at_mco"), 0.0),
            security_deposit=_safe_float(request.POST.get("security_deposit"), 0.0),
            new_meter_number=request.POST.get("new_meter_number", "").strip(),
            new_initial_reading=_safe_float(request.POST.get("new_initial_reading"), 0.0),
            dps_principal=_safe_float(request.POST.get("dps_principal"), 0.0),
            prior_due_date=_parse_date(due_str) if due_str else None,
            recovery_days=int(_safe_float(request.POST.get("recovery_days"), 365)),
        )
        messages.success(request, f"MCO {evt['mco_id']} completed: {cid} converted to PREPAID.")
        return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=profile")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('rms:mco')}?tab=p2p")


@require_POST
def mco_net_meter(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        evt = rms_bridge.execute_mco_net_meter_conversion(
            request,
            consumer_id=cid,
            mco_date=request.POST.get("mco_date", date.today().isoformat()),
            new_meter_number=request.POST.get("new_meter_number", "").strip(),
            solar_capacity_kw=_safe_float(request.POST.get("solar_capacity_kw"), 5.0),
            initial_import_cumulative=_safe_float(request.POST.get("initial_import_cumulative"), 0.0),
            initial_export_cumulative=_safe_float(request.POST.get("initial_export_cumulative"), 0.0),
            old_final_reading=_safe_float(request.POST.get("old_final_reading"), 0.0),
        )
        messages.success(request, f"MCO {evt['mco_id']} completed: Solar Net-Meter enabled on {cid}.")
        return redirect(f"{reverse('rms:readings')}?consumer={cid}")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('rms:mco')}?tab=netmeter")


@require_POST
def mco_replace(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        evt = rms_bridge.execute_mco_meter_replacement(
            request,
            consumer_id=cid,
            mco_date=request.POST.get("mco_date", date.today().isoformat()),
            old_final_reading=_safe_float(request.POST.get("old_final_reading"), 0.0),
            new_meter_number=request.POST.get("new_meter_number", "").strip(),
            new_initial_reading=_safe_float(request.POST.get("new_initial_reading"), 0.0),
            remarks=request.POST.get("remarks", "Defective / Routine MCO replacement").strip(),
        )
        messages.success(request, f"MCO {evt['mco_id']} completed: Meter replaced on {cid}.")
        return redirect(f"{reverse('rms:mco')}?tab=replace")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('rms:mco')}?tab=replace")


# =====================================================================
# GRID DIRECTORY (READ-ONLY NETWORK HIERARCHY & 99K CONSUMERS)
# =====================================================================


@require_GET
def grid_directory(request: HttpRequest) -> HttpResponse:
    query = request.GET.get("q", "")
    circle_id = request.GET.get("circle", "")
    district_id = request.GET.get("district", "")
    category = request.GET.get("category", "")
    try:
        page = max(1, int(request.GET.get("page", "1")))
    except ValueError:
        page = 1

    directory = storage.get_grid_directory(
        query=query,
        circle_id=circle_id,
        district_id=district_id,
        category=category,
        page=page,
    )
    return render(
        request,
        "rms/grid.html",
        {
            "nav": "grid",
            "directory": directory,
            "q": query,
            "selected_circle": circle_id,
            "selected_district": district_id,
            "selected_category": category,
            "categories": ["Residential", "Commercial", "Agricultural", "Industrial"],
        },
    )


@require_POST
def grid_onboard_solar(request: HttpRequest) -> HttpResponse:
    cno = request.POST.get("consumer_no", "").strip()
    try:
        info = storage.fetch_grid_consumer_details(cno)
        solar_id = f"SOL-{info['consumer_no']}"
        ctype = "ST" if info["category"] == "Industrial" else "NON_ST"
        rms_bridge.register_rms_consumer(
            request,
            consumer_id=solar_id,
            name=info["name"],
            address=info["address"],
            tariff_category=info["mapped_tariff"],
            billing_mode="PREPAID",
            consumer_type=ctype,
            has_solar_net_meter=True,
            meter_number=f"SM-{info['consumer_no']}",
            sanctioned_load_kw=float(info["load_kw"]),
            solar_capacity_kw=round(max(1.0, float(info["load_kw"])), 2),
            current_reading=1000.0,
        )
        messages.success(
            request,
            f"Onboarded {info['consumer_no']} ({info['name']}) into Consumer Master as Solar Net-Meter account {solar_id}.",
        )
        return redirect(f"{reverse('rms:readings')}?consumer={solar_id}")
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("rms:grid")


@require_POST
def grid_onboard_prepaid(request: HttpRequest) -> HttpResponse:
    cno = request.POST.get("consumer_no", "").strip()
    try:
        info = storage.fetch_grid_consumer_details(cno)
        cid = storage.migrate_prepaid(
            request,
            old_acc=info["consumer_no"],
            name=info["name"],
            address=info["address"],
            category_id=info["mapped_tariff"],
            old_arrear=0.0,
            security_dep=1000.0,
            load_kw=float(info["load_kw"]),
            prev_r=400.0,
            mig_r=450.0,
            mig_date=date.today(),
            recovery_days=365,
        )
        ctype = "ST" if info["category"] == "Industrial" else "NON_ST"
        rms_bridge._sync_session_from_legacy(request) if storage.get_storage_mode(request) == storage.SESSION_MODE else None
        if storage.get_storage_mode(request) == storage.DB_MODE:
            RMSConsumerAccount.objects.filter(consumer_id=cid).delete()
            rms_bridge.register_rms_consumer(
                request,
                consumer_id=cid,
                name=info["name"],
                address=info["address"],
                tariff_category=info["mapped_tariff"],
                billing_mode="PREPAID",
                consumer_type=ctype,
                has_solar_net_meter=False,
                meter_number=f"SM-{cid}",
                sanctioned_load_kw=float(info["load_kw"]),
                current_reading=450.0,
            )
        messages.success(
            request,
            f"Converted Neon consumer {info['consumer_no']} ({info['name']}) to Smart Prepaid {cid}.",
        )
        return redirect(f"{reverse('rms:readings')}?consumer={cid}")
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("rms:grid")


# =====================================================================
# SOLARNET 360
# =====================================================================


@require_GET
def solar_dashboard(request: HttpRequest) -> HttpResponse:
    rms_bridge.ensure_demo_present(request)
    selected_id = request.GET.get("consumer")
    subtab = request.GET.get("tab", "energy")
    workspace = storage.get_solar_workspace(request, selected_id)
    chart_data = workspace.pop("chart_data", {"labels": [], "imports": [], "exports": [], "credits": []})
    return render(
        request,
        "rms/solar.html",
        {
            "nav": "solar",
            "subtab": subtab,
            "today_str": date.today().isoformat(),
            "chart_payload": json.dumps(chart_data),
            **workspace,
        },
    )


@require_POST
def solar_register(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    meter_no = request.POST.get("meter_number", "").strip()
    if not cid or not meter_no:
        messages.error(request, "Consumer ID and Meter Serial Number are required.")
        return redirect("rms:solar")
    try:
        reg_max = _safe_float(request.POST.get("meter_register_max_kwh"), 0.0)
        storage.create_solar_consumer(
            request,
            consumer_id=cid,
            meter_number=meter_no,
            name=request.POST.get("name", "").strip(),
            address=request.POST.get("address", "").strip(),
            solar_connection_flag=True,
            tariff_category=request.POST.get("tariff_category", "RES-101"),
            solar_commissioning_date=request.POST.get("solar_commissioning_date", "2026-01-01"),
            billing_cycle=request.POST.get("billing_cycle", "2026-12").strip(),
            sanctioned_load_kw=_safe_float(request.POST.get("sanctioned_load_kw"), 5.0),
            solar_capacity_kw=_safe_float(request.POST.get("solar_capacity_kw"), 5.0),
            last_import_cumulative_kwh=_safe_float(request.POST.get("last_import_cumulative_kwh"), 0.0),
            last_export_cumulative_kwh=_safe_float(request.POST.get("last_export_cumulative_kwh"), 0.0),
            energy_credit_balance_kwh=_safe_float(request.POST.get("energy_credit_balance_kwh"), 0.0),
            meter_register_max_kwh=reg_max if reg_max > 0 else None,
        )
        messages.success(request, f"Registered solar consumer {cid} ({meter_no}).")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:solar')}?consumer={cid}")


@require_POST
def solar_daily_submit(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    source_type = request.POST.get("source_type", "INTERVAL")
    meter_status = request.POST.get("meter_status", "OK")
    reading_date = request.POST.get("reading_date", "").strip()
    try:
        sol_gen = _safe_float(request.POST.get("solar_generation_kwh"), 0.0)
        out = storage.submit_solar_daily(
            request,
            cid,
            reading_date=reading_date,
            source_type=source_type,
            meter_status=meter_status,
            daily_import_kwh=_safe_float(request.POST.get("daily_import_kwh"))
            if source_type == "INTERVAL"
            else None,
            daily_export_kwh=_safe_float(request.POST.get("daily_export_kwh"))
            if source_type == "INTERVAL"
            else None,
            import_cumulative_kwh=_safe_float(request.POST.get("import_cumulative_kwh"))
            if source_type == "CUMULATIVE_DELTA"
            else None,
            export_cumulative_kwh=_safe_float(request.POST.get("export_cumulative_kwh"))
            if source_type == "CUMULATIVE_DELTA"
            else None,
            max_demand_kw=_safe_float(request.POST.get("max_demand_kw"), 0.0),
            solar_generation_kwh=sol_gen if sol_gen > 0 else None,
        )
        if out["status"] == "POSTED":
            b = out["daily_bill"]
            messages.success(
                request,
                f"Posted {b['reading_date']}: Net {b['daily_net_kwh']:+.2f} kWh | "
                f"Closing Credit {b['closing_credit_kwh']:.2f} kWh | "
                f"Provisional Energy Payable Rs. {b['provisional_payable_energy_only']:.2f}",
            )
        elif out["status"] == "NO_POSTING_MISSING_DATA":
            messages.warning(
                request,
                f"MDM event {meter_status} recorded on {reading_date}. Missing readings are never treated as zero.",
            )
        else:
            messages.error(
                request,
                f"Validation failed ({out['energy_record']['reading_status']}): {out.get('reason')}",
            )
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:solar')}?consumer={cid}")


@require_POST
def solar_correct(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    reading_date = request.POST.get("reading_date", "").strip()
    try:
        corr = storage.correct_solar_daily(
            request,
            cid,
            reading_date=reading_date,
            corrected_import_kwh=_safe_float(request.POST.get("corrected_import_kwh")),
            corrected_export_kwh=_safe_float(request.POST.get("corrected_export_kwh")),
            reason=request.POST.get("reason", "MDM register audit correction").strip(),
        )
        rep_bill = corr["replacement"]["daily_bill"]
        messages.success(
            request,
            f"Reversed & replaced {reading_date}. Updated credit balance: {rep_bill['closing_credit_kwh']:.2f} kWh.",
        )
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:solar')}?consumer={cid}&tab=ledger")


@require_POST
def solar_settle(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        res = storage.settle_solar_month(
            request,
            cid,
            recorded_max_demand_kw=_safe_float(request.POST.get("recorded_max_demand_kw"), 0.0),
            is_demand_tariff=request.POST.get("is_demand_tariff") == "on",
        )
        messages.success(
            request,
            f"Settled {res['billing_period']}: Regulatory Bill Rs. {res['total_regulatory_bill']:.2f} | "
            f"Carry-forward Credit {res['closing_carry_forward_credit_kwh']:.2f} kWh.",
        )
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:solar')}?consumer={cid}&tab=settlement")


@require_GET
def solar_settlement_pdf(request: HttpRequest, consumer_id: str, billing_period: str) -> HttpResponse:
    pair = storage.get_solar_pdf_inputs(request, consumer_id, billing_period)
    if not pair:
        raise Http404("Solar settlement not found.")
    consumer, payload = pair
    pdf_bytes = PDFGenerator.generate_solar_settlement_bill(consumer, payload)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = (
        f'attachment; filename="Solar_Settlement_{consumer_id}_{billing_period}.pdf"'
    )
    return resp


# =====================================================================
# PREPAID SIMULATOR
# =====================================================================


@require_GET
def prepaid_dashboard(request: HttpRequest) -> HttpResponse:
    rms_bridge.ensure_demo_present(request)
    selected_id = request.GET.get("consumer")
    workspace = storage.get_prepaid_workspace(request, selected_id)
    active_consumer = workspace.get("active_consumer")
    section = request.GET.get("section", "conversion" if not active_consumer else "profile")
    chart_data = workspace.pop(
        "chart_data", {"labels": [], "normal": [], "offpeak": [], "peak": [], "wallet": []}
    )
    return render(
        request,
        "rms/prepaid.html",
        {
            "nav": "prepaid",
            "section": section,
            "today_str": date.today().isoformat(),
            "prepaid_chart_payload": json.dumps(chart_data),
            **workspace,
        },
    )


@require_POST
def prepaid_dps_preview(request: HttpRequest) -> HttpResponse:
    try:
        principal = _safe_float(request.POST.get("dps_principal"), 0.0)
        due_str = request.POST.get("prior_due_date", "")
        mig_str = request.POST.get("mig_date", "")
        if due_str and mig_str:
            res = DPSEngine.calculate(principal, _parse_date(due_str), _parse_date(mig_str))
            return HttpResponse(
                f'<div class="text-sm font-semibold text-amber-800">Estimated DPS: Rs. {res["dps"]:.2f} '
                f'({res["months"]} month(s) @ 1.5%/mo after 10-day grace)</div>'
            )
    except (ValueError, TypeError) as exc:
        return HttpResponse(f'<div class="text-sm text-red-600">{exc}</div>')
    return HttpResponse('<div class="text-sm text-slate-500">Enter due date and conversion date.</div>')


@require_POST
def prepaid_migrate(request: HttpRequest) -> HttpResponse:
    try:
        mig_date = _parse_date(request.POST.get("mig_date", date.today().isoformat()))
        prior_due_str = request.POST.get("prior_due_date", "").strip()
        prior_due = _parse_date(prior_due_str) if prior_due_str else None
        cid = storage.migrate_prepaid(
            request,
            old_acc=request.POST.get("old_acc", "").strip(),
            name=request.POST.get("name", "Consumer"),
            address=request.POST.get("address", "Sector 4, Zone North"),
            category_id=request.POST.get("category_id", "RES-101"),
            old_arrear=_safe_float(request.POST.get("old_arrear"), 0.0),
            security_dep=_safe_float(request.POST.get("security_dep"), 0.0),
            load_kw=_safe_float(request.POST.get("load_kw"), 2.0),
            prev_r=_safe_float(request.POST.get("prev_r"), 0.0),
            mig_r=_safe_float(request.POST.get("mig_r"), 0.0),
            mig_date=mig_date,
            dps_principal=_safe_float(request.POST.get("dps_principal"), 0.0),
            prior_due_date=prior_due,
            recovery_days=int(_safe_float(request.POST.get("recovery_days"), 365)),
        )
        messages.success(request, f"Converted legacy account to Smart Prepaid ID: {cid}.")
        return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=profile")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('rms:prepaid')}?section=conversion")


@require_POST
def prepaid_dcc_submit(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    is_non_com = request.POST.get("is_non_com") == "on"
    try:
        log = storage.post_prepaid_dcc(
            request,
            cid,
            reading_date=request.POST.get("reading_date", date.today().isoformat()),
            units_normal=0.0 if is_non_com else _safe_float(request.POST.get("units_normal"), 0.0),
            units_offpeak=0.0 if is_non_com else _safe_float(request.POST.get("units_offpeak"), 0.0),
            units_peak=0.0 if is_non_com else _safe_float(request.POST.get("units_peak"), 0.0),
            max_demand=_safe_float(request.POST.get("max_demand"), 0.0),
            is_non_com=is_non_com,
        )
        messages.success(
            request,
            f"Daily DCC processed for {log['Date']}: {log['Total Units']} kWh | "
            f"Deducted Rs. {log['Total Deducted']:.2f} | Wallet Rs. {log['Wallet']:.2f}",
        )
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=readings")


@require_POST
def prepaid_recharge(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        new_bal = storage.recharge_prepaid(request, cid, _safe_float(request.POST.get("amount"), 0.0))
        messages.success(request, f"Wallet recharged. Updated balance: Rs. {new_bal:.2f}")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=finance")


@require_POST
def prepaid_finance_txn(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    event_type = request.POST.get("event_type", "CR_DR_ADJ").strip()
    txn_date = request.POST.get("txn_date", date.today().isoformat()).strip()
    remarks = request.POST.get("remarks", "").strip()
    try:
        row = storage.apply_prepaid_finance(
            request,
            cid,
            event_type=event_type,
            amount=_safe_float(request.POST.get("amount"), 0.0),
            txn_date=txn_date,
            remarks=remarks,
        )
        messages.success(
            request,
            f"Recorded {event_type} ({row['remarks']}) in DCC & Ledger. Wallet: Rs. {row['wallet_after']:.2f}",
        )
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=ledger")


@require_POST
def prepaid_arrear(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        paid = storage.pay_prepaid_arrear(
            request,
            cid,
            _safe_float(request.POST.get("amount"), 0.0),
            int(_safe_float(request.POST.get("recovery_days"), 365)),
        )
        messages.success(request, f"Arrear payment of Rs. {paid:.2f} applied and installment revised.")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=finance")


@require_POST
def prepaid_settle(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        res = storage.settle_prepaid_month(request, cid)
        messages.success(
            request,
            f"Monthly settlement posted for {res['month']}: Shadow Bill Rs. {res['shadow_bill']:.2f} | "
            f"True-Up Adj Rs. {res['adjustment']:+.2f}",
        )
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=settlement")


@require_GET
def prepaid_conversion_pdf(request: HttpRequest, consumer_id: str) -> HttpResponse:
    pair = storage.get_prepaid_pdf_inputs(request, consumer_id, month=None)
    if not pair:
        raise Http404("Conversion details not found.")
    consumer, details = pair
    pdf_bytes = PDFGenerator.generate_conversion_bill(consumer, details)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="Conversion_Bill_{consumer_id}.pdf"'
    return resp


@require_GET
def prepaid_settlement_pdf(request: HttpRequest, consumer_id: str, month: str) -> HttpResponse:
    pair = storage.get_prepaid_pdf_inputs(request, consumer_id, month=month)
    if not pair:
        raise Http404("Prepaid settlement not found.")
    consumer, payload = pair
    pdf_bytes = PDFGenerator.generate_settlement_bill(consumer, payload)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="Invoice_{consumer_id}_{month}.pdf"'
    return resp


# =====================================================================
# REGULATORY ASSESSMENTS & SERVICES
# =====================================================================


@require_GET
def assessments_view(request: HttpRequest) -> HttpResponse:
    rms_bridge.ensure_demo_present(request)
    return render(
        request,
        "rms/assessments.html",
        {
            "nav": "assessments",
            "consumers": storage.list_prepaid_consumers_simple(request),
            "tariffs": storage.list_tariffs(request),
            "lfdh_factors": LFDHEngine.FACTORS,
            "today_str": date.today().isoformat(),
        },
    )


@require_POST
def amend_master_data(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        changed = storage.amend_prepaid_master(
            request,
            cid,
            _safe_float(request.POST.get("new_load_kw"), 0.0),
            request.POST.get("new_category_id", "RES-101"),
        )
        if changed:
            messages.success(request, f"Updated master data for {cid}.")
        else:
            messages.info(request, "No changes detected.")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect("rms:assessments")


@require_POST
def calc_defective_meter(request: HttpRequest) -> HttpResponse:
    try:
        out_date = _parse_date(request.POST.get("out_of_order_date", ""))
        rep_date = _parse_date(request.POST.get("replacement_date", ""))
        outage_days = (rep_date - out_date).days
        if outage_days <= 0:
            raise ValueError("Replacement / assessment end date must be after out-of-order date.")
        check_u = _safe_float(request.POST.get("check_units"), 0.0)
        res = MeterAssessmentEngine.assess_defective_meter(
            history_units=_safe_float(request.POST.get("history_units"), 0.0),
            history_months=int(_safe_float(request.POST.get("history_months"), 12)),
            outage_days=outage_days,
            previously_billed_units=_safe_float(request.POST.get("billed_units"), 0.0),
            check_meter_units=check_u if check_u > 0 else None,
            monthly_minimum_units=_safe_float(request.POST.get("minimum_units"), 0.0),
        )
        return render(
            request,
            "rms/partials/assessment_result.html",
            {
                "kind": "defective",
                "meter_event": request.POST.get("meter_event", "Defective"),
                "outage_days": outage_days,
                "result": res,
            },
        )
    except (ValueError, TypeError) as exc:
        return render(request, "rms/partials/assessment_result.html", {"error": str(exc)})


@require_POST
def calc_demand_floor(request: HttpRequest) -> HttpResponse:
    try:
        res = DemandAssessmentEngine.billing_demand(
            recorded_md_kw=_safe_float(request.POST.get("recorded_md"), 0.0),
            contract_demand_kw=_safe_float(request.POST.get("contract_demand"), 0.0),
        )
        return render(
            request,
            "rms/partials/assessment_result.html",
            {"kind": "demand", "result": res},
        )
    except (ValueError, TypeError) as exc:
        return render(request, "rms/partials/assessment_result.html", {"error": str(exc)})


@require_POST
def calc_lfdh(request: HttpRequest) -> HttpResponse:
    try:
        category = request.POST.get("lfdh_category", "Domestic power")
        factor = LFDHEngine.FACTORS[category]
        assessed = LFDHEngine.assess(
            load_kw=_safe_float(request.POST.get("lfdh_load"), 0.0),
            factor=factor,
            days=int(_safe_float(request.POST.get("lfdh_days"), 30)),
            hours_per_day=_safe_float(request.POST.get("lfdh_hours"), 12.0),
        )
        return render(
            request,
            "rms/partials/assessment_result.html",
            {"kind": "lfdh", "category": category, "factor": factor, "assessed": assessed},
        )
    except (ValueError, TypeError, KeyError) as exc:
        return render(request, "rms/partials/assessment_result.html", {"error": str(exc)})


# =====================================================================
# TARIFF MASTERS & API GUIDE
# =====================================================================


@require_GET
def tariffs_view(request: HttpRequest) -> HttpResponse:
    tariffs_data = []
    for d in storage.list_tariffs(request):
        d = dict(d)
        d["display_slabs"] = [
            {
                "upto": "Above" if (s.get("Upto KWh", 0) or 0) > 90000 else s.get("Upto KWh", s.get("upto")),
                "rate": s.get("Rate (₹)", s.get("rate")),
            }
            for s in d["slabs"]
        ]
        tariffs_data.append(d)
    return render(
        request,
        "rms/tariffs.html",
        {"nav": "tariffs", "tariffs": tariffs_data},
    )


@require_POST
def tariff_generate_random(request: HttpRequest) -> HttpResponse:
    cat_id = request.POST.get("cat_id", "").strip() or None
    name = request.POST.get("name", "").strip() or None
    t = storage.create_random_tariff(request, cat_id=cat_id, name=name)
    messages.success(request, f"Generated synthetic tariff category {t['cat_id']} ({t['name']}).")
    return redirect("rms:tariffs")


@require_GET
def api_guide_view(request: HttpRequest) -> HttpResponse:
    pdf_path = Path(__file__).resolve().parents[1] / "output" / "pdf" / "VoltEngine_API_Guide.pdf"
    return render(
        request,
        "rms/api_guide.html",
        {"nav": "api_guide", "has_api_pdf": pdf_path.is_file()},
    )


@require_GET
def api_guide_pdf(request: HttpRequest) -> FileResponse:
    pdf_path = Path(__file__).resolve().parents[1] / "output" / "pdf" / "VoltEngine_API_Guide.pdf"
    if not pdf_path.is_file():
        raise Http404("API Guide PDF not found.")
    return FileResponse(
        open(pdf_path, "rb"),
        as_attachment=True,
        filename="VoltEngine_API_Guide.pdf",
        content_type="application/pdf",
    )
