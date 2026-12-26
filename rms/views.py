"""Views for VoltEngine RMS & SolarNet 360 Django web application."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict

from django.contrib import messages
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from billing.pdf_generator import PDFGenerator
from billing.simulator_engines import (
    DPSEngine,
    DemandAssessmentEngine,
    LFDHEngine,
    MeterAssessmentEngine,
)
from billing.solar_daily import ACTIVE_READING_STATUSES
from rms.models import (
    PrepaidConsumerRecord,
    PrepaidSettlementRecord,
    SolarConsumerRecord,
    SolarMonthlySettlementModel,
    TariffCategory,
)
from rms.services import (
    correct_solar_reading_db,
    ensure_default_tariffs,
    migrate_postpaid_consumer,
    post_prepaid_daily_dcc,
    process_prepaid_arrear_payment,
    process_prepaid_recharge,
    seed_demo_portfolio,
    settle_prepaid_month,
    settle_solar_month_db,
    submit_solar_daily_reading,
)


def _parse_date(val: str) -> date:
    return datetime.strptime(val.strip(), "%Y-%m-%d").date()


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or str(val).strip() == "":
        return default
    return float(val)


@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok", "service": "voltengine-rms"})


@require_GET
def overview(request: HttpRequest) -> HttpResponse:
    ensure_default_tariffs()
    solar_consumers = SolarConsumerRecord.objects.all()
    prepaid_consumers = PrepaidConsumerRecord.objects.all()
    tariffs = TariffCategory.objects.all()

    total_credit = sum(c.energy_credit_balance_kwh for c in solar_consumers)
    total_wallet = sum(c.wallet_balance for c in prepaid_consumers)
    context = {
        "nav": "overview",
        "solar_count": solar_consumers.count(),
        "prepaid_count": prepaid_consumers.count(),
        "tariff_count": tariffs.count(),
        "total_solar_credit": round(total_credit, 2),
        "total_prepaid_wallet": round(total_wallet, 2),
        "recent_solar": solar_consumers[:5],
        "recent_prepaid": prepaid_consumers[:5],
    }
    return render(request, "rms/overview.html", context)


@require_POST
def seed_demo(request: HttpRequest) -> HttpResponse:
    res = seed_demo_portfolio()
    if res["solar_created"] or res["prepaid_created"]:
        messages.success(
            request,
            "Demo portfolio loaded: SOL-100245 (SolarNet 360) and PRE-KNO-001 (Prepaid ToD).",
        )
    else:
        messages.info(request, "Demo consumers SOL-100245 and PRE-KNO-001 are already present.")
    next_url = request.POST.get("next") or reverse("rms:overview")
    return redirect(next_url)


# =====================================================================
# SOLARNET 360
# =====================================================================

@require_GET
def solar_dashboard(request: HttpRequest) -> HttpResponse:
    ensure_default_tariffs()
    consumers = list(SolarConsumerRecord.objects.all())
    tariffs = list(TariffCategory.objects.all())
    selected_id = request.GET.get("consumer")
    active_consumer = None
    if selected_id:
        active_consumer = SolarConsumerRecord.objects.filter(consumer_id=selected_id).first()
    if active_consumer is None and consumers:
        active_consumer = consumers[0]

    subtab = request.GET.get("tab", "energy")
    context: Dict[str, Any] = {
        "nav": "solar",
        "subtab": subtab,
        "consumers": consumers,
        "active_consumer": active_consumer,
        "tariffs": tariffs,
        "today_str": date.today().isoformat(),
    }

    if active_consumer:
        energy_records = list(active_consumer.energy_records.all())
        ledger_entries = list(active_consumer.ledger_entries.all())
        daily_bills = list(active_consumer.daily_bills.all())
        settlements = list(active_consumer.settlements.all())

        month_verified = [
            r
            for r in energy_records
            if r.reading_date.startswith(active_consumer.billing_cycle)
            and r.reading_status in ACTIVE_READING_STATUSES
        ]
        mtd_import = round(sum(r.import_kwh or 0.0 for r in month_verified), 2)
        mtd_export = round(sum(r.export_kwh or 0.0 for r in month_verified), 2)
        mtd_net = round(mtd_import - mtd_export, 2)
        latest_status = energy_records[-1].reading_status if energy_records else "NO_READINGS"
        latest_alert = daily_bills[-1].underperformance_alert if daily_bills else None

        chart_labels = [r.reading_date for r in month_verified]
        chart_imports = [r.import_kwh or 0.0 for r in month_verified]
        chart_exports = [r.export_kwh or 0.0 for r in month_verified]
        verified_ledger = [
            e
            for e in ledger_entries
            if e.billing_period == active_consumer.billing_cycle
            and e.transaction_status in {"POSTED", "REPLACEMENT"}
        ]
        chart_credits = [e.closing_credit for e in verified_ledger[-len(chart_labels):]] if chart_labels else []

        active_dates = [
            r.reading_date for r in energy_records if r.reading_status in ACTIVE_READING_STATUSES
        ]

        context.update(
            {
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
                "chart_payload": json.dumps(
                    {
                        "labels": chart_labels,
                        "imports": chart_imports,
                        "exports": chart_exports,
                        "credits": chart_credits,
                    }
                ),
            }
        )

    return render(request, "rms/solar.html", context)


@require_POST
def solar_register(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    meter_no = request.POST.get("meter_number", "").strip()
    if not cid or not meter_no:
        messages.error(request, "Consumer ID and Meter Serial Number are required.")
        return redirect("rms:solar")
    if SolarConsumerRecord.objects.filter(consumer_id=cid).exists():
        messages.warning(request, f"Solar consumer {cid} already exists.")
        return redirect(f"{reverse('rms:solar')}?consumer={cid}")

    try:
        reg_max = _safe_float(request.POST.get("meter_register_max_kwh"), 0.0)
        SolarConsumerRecord.objects.create(
            consumer_id=cid,
            meter_number=meter_no,
            name=request.POST.get("name", "").strip(),
            address=request.POST.get("address", "").strip(),
            solar_connection_flag=True,
            tariff_category=request.POST.get("tariff_category", "DS-II"),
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
        out = submit_solar_daily_reading(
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
    except (ValueError, TypeError, SolarConsumerRecord.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:solar')}?consumer={cid}")


@require_POST
def solar_correct(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    reading_date = request.POST.get("reading_date", "").strip()
    try:
        corr = correct_solar_reading_db(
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
    except (ValueError, TypeError, SolarConsumerRecord.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:solar')}?consumer={cid}&tab=ledger")


@require_POST
def solar_settle(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        res = settle_solar_month_db(
            cid,
            recorded_max_demand_kw=_safe_float(request.POST.get("recorded_max_demand_kw"), 0.0),
            is_demand_tariff=request.POST.get("is_demand_tariff") == "on",
        )
        messages.success(
            request,
            f"Settled {res['billing_period']}: Regulatory Bill Rs. {res['total_regulatory_bill']:.2f} | "
            f"Carry-forward Credit {res['closing_carry_forward_credit_kwh']:.2f} kWh.",
        )
    except (ValueError, TypeError, SolarConsumerRecord.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:solar')}?consumer={cid}&tab=settlement")


@require_GET
def solar_settlement_pdf(request: HttpRequest, consumer_id: str, billing_period: str) -> HttpResponse:
    consumer = get_object_or_404(SolarConsumerRecord, consumer_id=consumer_id)
    settlement = get_object_or_404(
        SolarMonthlySettlementModel, consumer=consumer, billing_period=billing_period
    )
    pdf_bytes = PDFGenerator.generate_solar_settlement_bill(consumer, settlement.payload)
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
    ensure_default_tariffs()
    consumers = list(PrepaidConsumerRecord.objects.all())
    tariffs = list(TariffCategory.objects.all())
    selected_id = request.GET.get("consumer")
    active_consumer = None
    if selected_id:
        active_consumer = PrepaidConsumerRecord.objects.filter(consumer_id=selected_id).first()
    if active_consumer is None and consumers:
        active_consumer = consumers[0]

    section = request.GET.get("section", "conversion" if not active_consumer else "profile")
    context: Dict[str, Any] = {
        "nav": "prepaid",
        "section": section,
        "consumers": consumers,
        "active_consumer": active_consumer,
        "tariffs": tariffs,
        "today_str": date.today().isoformat(),
    }

    if active_consumer:
        readings = list(active_consumer.readings.all())
        ledger = list(active_consumer.ledger_entries.all())
        settlements = list(active_consumer.settlements.all())
        context.update(
            {
                "readings": list(reversed(readings)),
                "ledger_entries": list(reversed(ledger)),
                "settlements": settlements,
                "prepaid_chart_payload": json.dumps(
                    {
                        "labels": [r.reading_date for r in readings],
                        "normal": [r.units_normal for r in readings],
                        "offpeak": [r.units_offpeak for r in readings],
                        "peak": [r.units_peak for r in readings],
                        "wallet": [r.wallet_after for r in readings],
                    }
                ),
            }
        )

    return render(request, "rms/prepaid.html", context)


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
        rec = migrate_postpaid_consumer(
            old_acc=request.POST.get("old_acc", "").strip(),
            name=request.POST.get("name", "Consumer"),
            address=request.POST.get("address", "Patna, Bihar"),
            category_id=request.POST.get("category_id", "DS-II"),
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
        messages.success(request, f"Converted legacy account to Smart Prepaid ID: {rec.consumer_id}.")
        return redirect(f"{reverse('rms:prepaid')}?consumer={rec.consumer_id}&section=profile")
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('rms:prepaid')}?section=conversion")


@require_POST
def prepaid_dcc_submit(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    is_non_com = request.POST.get("is_non_com") == "on"
    try:
        log = post_prepaid_daily_dcc(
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
    except (ValueError, TypeError, PrepaidConsumerRecord.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=readings")


@require_POST
def prepaid_recharge(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        new_bal = process_prepaid_recharge(cid, _safe_float(request.POST.get("amount"), 0.0))
        messages.success(request, f"Wallet recharged. Updated balance: Rs. {new_bal:.2f}")
    except (ValueError, TypeError, PrepaidConsumerRecord.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=finance")


@require_POST
def prepaid_arrear(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        paid = process_prepaid_arrear_payment(
            cid,
            _safe_float(request.POST.get("amount"), 0.0),
            int(_safe_float(request.POST.get("recovery_days"), 365)),
        )
        messages.success(request, f"Arrear payment of Rs. {paid:.2f} applied and installment revised.")
    except (ValueError, TypeError, PrepaidConsumerRecord.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=finance")


@require_POST
def prepaid_settle(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        res = settle_prepaid_month(cid)
        messages.success(
            request,
            f"Monthly settlement posted for {res['month']}: Shadow Bill Rs. {res['shadow_bill']:.2f} | "
            f"True-Up Adj Rs. {res['adjustment']:+.2f}",
        )
    except (ValueError, TypeError, PrepaidConsumerRecord.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('rms:prepaid')}?consumer={cid}&section=settlement")


@require_GET
def prepaid_conversion_pdf(request: HttpRequest, consumer_id: str) -> HttpResponse:
    consumer = get_object_or_404(PrepaidConsumerRecord, consumer_id=consumer_id)
    if not consumer.conversion_details:
        raise Http404("Conversion details not found.")
    pdf_bytes = PDFGenerator.generate_conversion_bill(consumer, consumer.conversion_details)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="Conversion_Bill_{consumer_id}.pdf"'
    return resp


@require_GET
def prepaid_settlement_pdf(request: HttpRequest, consumer_id: str, month: str) -> HttpResponse:
    consumer = get_object_or_404(PrepaidConsumerRecord, consumer_id=consumer_id)
    settlement = get_object_or_404(PrepaidSettlementRecord, consumer=consumer, month=month)
    pdf_bytes = PDFGenerator.generate_settlement_bill(consumer, settlement.payload)
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="Invoice_{consumer_id}_{month}.pdf"'
    return resp


# =====================================================================
# BIHAR ASSESSMENTS & SERVICES
# =====================================================================

@require_GET
def assessments_view(request: HttpRequest) -> HttpResponse:
    ensure_default_tariffs()
    consumers = list(PrepaidConsumerRecord.objects.all())
    tariffs = list(TariffCategory.objects.all())
    return render(
        request,
        "rms/assessments.html",
        {
            "nav": "assessments",
            "consumers": consumers,
            "tariffs": tariffs,
            "lfdh_factors": LFDHEngine.FACTORS,
            "today_str": date.today().isoformat(),
        },
    )


@require_POST
def amend_master_data(request: HttpRequest) -> HttpResponse:
    cid = request.POST.get("consumer_id", "").strip()
    try:
        rec = PrepaidConsumerRecord.objects.get(consumer_id=cid)
        new_load = _safe_float(request.POST.get("new_load_kw"), rec.load_kw)
        new_cat = request.POST.get("new_category_id", rec.category_id)
        if new_load <= 0:
            raise ValueError("Sanctioned load must be greater than zero.")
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
            messages.success(request, f"Updated master data for {cid}.")
        else:
            messages.info(request, "No changes detected.")
    except (ValueError, TypeError, PrepaidConsumerRecord.DoesNotExist) as exc:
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
    ensure_default_tariffs()
    tariffs_data = []
    for t in TariffCategory.objects.all():
        d = t.as_dict()
        d["display_slabs"] = [
            {
                "upto": "Above" if (s.get("Upto KWh", 0) or 0) > 90000 else s.get("Upto KWh", s.get("upto")),
                "rate": s.get("Rate (₹)", s.get("rate")),
            }
            for s in t.slabs
        ]
        tariffs_data.append(d)
    return render(
        request,
        "rms/tariffs.html",
        {"nav": "tariffs", "tariffs": tariffs_data},
    )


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
