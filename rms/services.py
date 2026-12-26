"""Service layer bridging Django ORM persistence and pure-Python VoltEngine cores."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from django.db import transaction

from billing.simulator_engines import (
    DEFAULT_TARIFF_CATEGORIES,
    DPSEngine,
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
from rms.models import (
    PrepaidConsumerRecord,
    PrepaidLedgerEntry,
    PrepaidReadingLog,
    PrepaidSettlementRecord,
    SolarConsumerRecord,
    SolarDailyBillModel,
    SolarDailyEnergyRecordModel,
    SolarEnergyLedgerModel,
    SolarMonthlySettlementModel,
    TariffCategory,
)


def ensure_default_tariffs() -> None:
    """Seed synthetic default tariffs if missing."""
    for cat_id, cfg in DEFAULT_TARIFF_CATEGORIES.items():
        TariffCategory.objects.get_or_create(
            cat_id=cat_id,
            defaults={
                "name": cfg["name"],
                "fixed_charge": cfg["fixed_charge"],
                "fc_subsidy_rate": cfg.get("fc_subsidy_rate", 0.0),
                "demand_rate": cfg["demand_rate"],
                "subsidy_rate": cfg["subsidy_rate"],
                "duty_rate": cfg["duty_rate"],
                "ed_subsidy_rate": cfg.get("ed_subsidy_rate", 0.0),
                "tod_peak_surcharge": cfg["tod_peak_surcharge"],
                "tod_offpeak_rebate": cfg["tod_offpeak_rebate"],
                "slabs": cfg["slabs"],
            },
        )


def get_tariff_dict(cat_id: str) -> Dict[str, Any]:
    ensure_default_tariffs()
    obj = TariffCategory.objects.filter(cat_id=cat_id).first()
    if obj:
        return obj.as_dict()
    raise ValueError(f"Unknown tariff category '{cat_id}'.")


# =====================================================================
# SOLARNET 360 ORM <-> ENGINE ADAPTERS
# =====================================================================

def _to_domain_solar_consumer(rec: SolarConsumerRecord) -> SolarConsumer:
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
    )


def _sync_solar_consumer_record(rec: SolarConsumerRecord, domain: SolarConsumer) -> None:
    rec.billing_cycle = domain.billing_cycle
    rec.last_import_cumulative_kwh = domain.last_import_cumulative_kwh
    rec.last_export_cumulative_kwh = domain.last_export_cumulative_kwh
    rec.last_reading_date = domain.last_reading_date
    rec.energy_credit_balance_kwh = domain.energy_credit_balance_kwh
    rec.status = domain.status
    rec.save()


def _load_solar_engine_for_consumer(rec: SolarConsumerRecord) -> SolarDailyAccountingEngine:
    engine = SolarDailyAccountingEngine()
    engine.energy_records = [
        SolarDailyEnergyRecord(
            record_id=r.record_id,
            consumer_id=rec.consumer_id,
            meter_number=r.meter_number,
            reading_date=r.reading_date,
            import_kwh=r.import_kwh,
            export_kwh=r.export_kwh,
            net_energy_kwh=r.net_energy_kwh,
            reading_status=r.reading_status,
            source_type=r.source_type,
            created_date=r.created_date,
            import_cumulative_kwh=r.import_cumulative_kwh,
            export_cumulative_kwh=r.export_cumulative_kwh,
            tod_import=r.tod_import,
            tod_export=r.tod_export,
            validation_notes=list(r.validation_notes or []),
            replaces_record_id=r.replaces_record_id,
        )
        for r in rec.energy_records.all()
    ]
    engine.ledger_entries = [
        SolarEnergyLedgerEntry(
            transaction_id=e.transaction_id,
            consumer_id=rec.consumer_id,
            transaction_date=e.transaction_date,
            opening_credit=e.opening_credit,
            import_kwh=e.import_kwh,
            export_kwh=e.export_kwh,
            credit_adjustment=e.credit_adjustment,
            billable_import_kwh=e.billable_import_kwh,
            closing_credit=e.closing_credit,
            billing_period=e.billing_period,
            transaction_status=e.transaction_status,
            source_reading_id=e.source_reading_id,
            notes=e.notes,
        )
        for e in rec.ledger_entries.all()
    ]
    engine.daily_bills = [
        SolarDailyBill(
            bill_id=b.bill_id,
            consumer_id=rec.consumer_id,
            reading_date=b.reading_date,
            billing_period=b.billing_period,
            reading_status=b.reading_status,
            import_kwh=b.import_kwh,
            export_kwh=b.export_kwh,
            daily_net_kwh=b.daily_net_kwh,
            opening_credit_kwh=b.opening_credit_kwh,
            closing_credit_kwh=b.closing_credit_kwh,
            billable_import_kwh=b.billable_import_kwh,
            provisional_energy_charge=b.provisional_energy_charge,
            provisional_subsidy=b.provisional_subsidy,
            provisional_tod_adjustment=b.provisional_tod_adjustment,
            provisional_fixed_charge_memo=b.provisional_fixed_charge_memo,
            provisional_demand_charge_memo=b.provisional_demand_charge_memo,
            provisional_duty_memo=b.provisional_duty_memo,
            provisional_payable_energy_only=b.provisional_payable_energy_only,
            provisional_total_estimated=b.provisional_total_estimated,
            slab_breakup=list(b.slab_breakup or []),
            underperformance_alert=b.underperformance_alert,
        )
        for b in rec.daily_bills.all()
    ]
    return engine


def _persist_solar_outputs(
    rec: SolarConsumerRecord,
    energy_dict: Optional[Dict[str, Any]],
    ledger_dict: Optional[Dict[str, Any]],
    bill_dict: Optional[Dict[str, Any]],
) -> None:
    if energy_dict:
        SolarDailyEnergyRecordModel.objects.create(
            record_id=energy_dict["record_id"],
            consumer=rec,
            meter_number=energy_dict["meter_number"],
            reading_date=energy_dict["reading_date"],
            import_kwh=energy_dict["import_kwh"],
            export_kwh=energy_dict["export_kwh"],
            net_energy_kwh=energy_dict["net_energy_kwh"],
            reading_status=energy_dict["reading_status"],
            source_type=energy_dict["source_type"],
            created_date=energy_dict["created_date"],
            import_cumulative_kwh=energy_dict["import_cumulative_kwh"],
            export_cumulative_kwh=energy_dict["export_cumulative_kwh"],
            tod_import=energy_dict["tod_import"],
            tod_export=energy_dict["tod_export"],
            validation_notes=energy_dict["validation_notes"],
            replaces_record_id=energy_dict["replaces_record_id"],
        )
    if ledger_dict:
        SolarEnergyLedgerModel.objects.create(
            transaction_id=ledger_dict["transaction_id"],
            consumer=rec,
            transaction_date=ledger_dict["transaction_date"],
            opening_credit=ledger_dict["opening_credit"],
            import_kwh=ledger_dict["import_kwh"],
            export_kwh=ledger_dict["export_kwh"],
            credit_adjustment=ledger_dict["credit_adjustment"],
            billable_import_kwh=ledger_dict["billable_import_kwh"],
            closing_credit=ledger_dict["closing_credit"],
            billing_period=ledger_dict["billing_period"],
            transaction_status=ledger_dict["transaction_status"],
            source_reading_id=ledger_dict["source_reading_id"],
            notes=ledger_dict["notes"],
        )
    if bill_dict:
        SolarDailyBillModel.objects.create(
            bill_id=bill_dict["bill_id"],
            consumer=rec,
            reading_date=bill_dict["reading_date"],
            billing_period=bill_dict["billing_period"],
            reading_status=bill_dict["reading_status"],
            import_kwh=bill_dict["import_kwh"],
            export_kwh=bill_dict["export_kwh"],
            daily_net_kwh=bill_dict["daily_net_kwh"],
            opening_credit_kwh=bill_dict["opening_credit_kwh"],
            closing_credit_kwh=bill_dict["closing_credit_kwh"],
            billable_import_kwh=bill_dict["billable_import_kwh"],
            provisional_energy_charge=bill_dict["provisional_energy_charge"],
            provisional_subsidy=bill_dict["provisional_subsidy"],
            provisional_tod_adjustment=bill_dict["provisional_tod_adjustment"],
            provisional_fixed_charge_memo=bill_dict["provisional_fixed_charge_memo"],
            provisional_demand_charge_memo=bill_dict["provisional_demand_charge_memo"],
            provisional_duty_memo=bill_dict["provisional_duty_memo"],
            provisional_payable_energy_only=bill_dict["provisional_payable_energy_only"],
            provisional_total_estimated=bill_dict["provisional_total_estimated"],
            slab_breakup=bill_dict["slab_breakup"],
            underperformance_alert=bill_dict["underperformance_alert"],
        )


@transaction.atomic
def submit_solar_daily_reading(
    consumer_id: str,
    *,
    reading_date: str,
    source_type: str,
    meter_status: str,
    daily_import_kwh: Optional[float] = None,
    daily_export_kwh: Optional[float] = None,
    import_cumulative_kwh: Optional[float] = None,
    export_cumulative_kwh: Optional[float] = None,
    max_demand_kw: float = 0.0,
    solar_generation_kwh: Optional[float] = None,
    tod_import: Optional[Dict[str, float]] = None,
    tod_export: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    rec = SolarConsumerRecord.objects.select_for_update().get(consumer_id=consumer_id)
    domain = _to_domain_solar_consumer(rec)
    tariff = get_tariff_dict(rec.tariff_category)
    engine = _load_solar_engine_for_consumer(rec)

    result = engine.process_daily_reading(
        consumer=domain,
        tariff=tariff,
        reading_date=reading_date,
        source_type=source_type,
        daily_import_kwh=daily_import_kwh,
        daily_export_kwh=daily_export_kwh,
        import_cumulative_kwh=import_cumulative_kwh,
        export_cumulative_kwh=export_cumulative_kwh,
        meter_status=meter_status,
        max_demand_kw=max_demand_kw,
        solar_generation_kwh=solar_generation_kwh,
        tod_import=tod_import,
        tod_export=tod_export,
    )
    _persist_solar_outputs(
        rec,
        result.get("energy_record"),
        result.get("ledger_entry"),
        result.get("daily_bill"),
    )
    _sync_solar_consumer_record(rec, domain)
    return result


@transaction.atomic
def correct_solar_reading_db(
    consumer_id: str,
    *,
    reading_date: str,
    corrected_import_kwh: float,
    corrected_export_kwh: float,
    reason: str,
) -> Dict[str, Any]:
    rec = SolarConsumerRecord.objects.select_for_update().get(consumer_id=consumer_id)
    domain = _to_domain_solar_consumer(rec)
    tariff = get_tariff_dict(rec.tariff_category)
    engine = _load_solar_engine_for_consumer(rec)

    corr = engine.correct_daily_reading(
        consumer=domain,
        tariff=tariff,
        reading_date=reading_date,
        corrected_import_kwh=corrected_import_kwh,
        corrected_export_kwh=corrected_export_kwh,
        reason=reason,
    )
    old_rec = SolarDailyEnergyRecordModel.objects.get(record_id=corr["reversed_record_id"])
    old_rec.reading_status = "REVERSED"
    notes = list(old_rec.validation_notes or [])
    notes.append(f"Reversed: {reason}")
    old_rec.validation_notes = notes
    old_rec.save()

    _persist_solar_outputs(rec, None, corr["reversal_ledger_entry"], None)
    rep = corr["replacement"]
    _persist_solar_outputs(
        rec, rep.get("energy_record"), rep.get("ledger_entry"), rep.get("daily_bill")
    )
    _sync_solar_consumer_record(rec, domain)
    return corr


@transaction.atomic
def settle_solar_month_db(
    consumer_id: str,
    *,
    recorded_max_demand_kw: float = 0.0,
    is_demand_tariff: bool = False,
) -> Dict[str, Any]:
    rec = SolarConsumerRecord.objects.select_for_update().get(consumer_id=consumer_id)
    if SolarMonthlySettlementModel.objects.filter(
        consumer=rec, billing_period=rec.billing_cycle
    ).exists():
        raise ValueError(f"Settlement for {rec.billing_cycle} is already posted.")

    domain = _to_domain_solar_consumer(rec)
    tariff = get_tariff_dict(rec.tariff_category)
    engine = _load_solar_engine_for_consumer(rec)

    settlement = SolarMonthlySettlementEngine().settle(
        consumer=domain,
        tariff=tariff,
        billing_period=rec.billing_cycle,
        energy_records=engine.energy_records,
        ledger_entries=engine.ledger_entries,
        daily_bills=engine.daily_bills,
        recorded_max_demand_kw=recorded_max_demand_kw,
        is_demand_tariff=is_demand_tariff,
    )
    SolarMonthlySettlementModel.objects.create(
        consumer=rec,
        billing_period=settlement["billing_period"],
        payload=settlement,
    )
    _sync_solar_consumer_record(rec, domain)
    return settlement


# =====================================================================
# PREPAID SIMULATOR ORM ADAPTERS
# =====================================================================

@transaction.atomic
def migrate_postpaid_consumer(
    *,
    old_acc: str,
    name: str,
    address: str,
    category_id: str,
    old_arrear: float,
    security_dep: float,
    load_kw: float,
    prev_r: float,
    mig_r: float,
    mig_date: date,
    dps_principal: float = 0.0,
    prior_due_date: Optional[date] = None,
    recovery_days: int = 365,
) -> PrepaidConsumerRecord:
    cid = f"PRE-{old_acc.strip()}"
    if PrepaidConsumerRecord.objects.filter(consumer_id=cid).exists():
        raise ValueError(f"Consumer {cid} already exists.")

    dps_amt = 0.0
    if dps_principal > 0 and prior_due_date is not None:
        dps_amt = DPSEngine.calculate(dps_principal, prior_due_date, mig_date)["dps"]

    tariff = get_tariff_dict(category_id)
    total_old_arrear = float(old_arrear) + float(dps_principal) + dps_amt
    mig = compute_migration_opening(
        old_acc=old_acc.strip(),
        old_arrear=total_old_arrear,
        security_dep=security_dep,
        load=load_kw,
        prev_r=prev_r,
        mig_r=mig_r,
        mig_date=mig_date,
        tariff=tariff,
        recovery_days=recovery_days,
    )
    mig["pdf_details"]["dps"] = dps_amt

    rec = PrepaidConsumerRecord.objects.create(
        consumer_id=mig["consumer_id"],
        name=name.strip() or "Consumer",
        address=address.strip() or "Sector 4, Zone North",
        category_id=category_id,
        wallet_balance=mig["new_wallet"],
        arrear_balance=mig["new_arrear"],
        load_kw=float(load_kw),
        installment_daily=mig["installment"]["daily"],
        installment_recovery_days=mig["installment"]["recovery_days"],
        last_reading=float(mig_r),
        current_billing_month=mig["start_month"],
        conversion_details=mig["pdf_details"],
    )
    PrepaidLedgerEntry.objects.create(
        consumer=rec,
        entry_date=str(mig_date),
        description=f"Legacy Unbilled Conv. ({mig['unbilled_units']} units - Flat Rate)",
        amount=-mig["total_unbilled"],
        entry_type="INFO",
        running_balance=mig["new_wallet"],
    )
    if mig["new_wallet"] > 0:
        PrepaidLedgerEntry.objects.create(
            consumer=rec,
            entry_date=str(mig_date),
            description="Opening Balance (Sec Dep Adj)",
            amount=mig["new_wallet"],
            entry_type="CREDIT",
            running_balance=mig["new_wallet"],
        )
    return rec


@transaction.atomic
def post_prepaid_daily_dcc(
    consumer_id: str,
    *,
    reading_date: str,
    units_normal: float,
    units_offpeak: float,
    units_peak: float,
    max_demand: float,
    is_non_com: bool = False,
    reading_status: Optional[str] = None,
    assessment_note: str = "",
) -> Dict[str, Any]:
    rec = PrepaidConsumerRecord.objects.select_for_update().get(consumer_id=consumer_id)
    tariff = get_tariff_dict(rec.category_id)
    out = compute_prepaid_daily_dcc(
        consumer=rec,
        tariff=tariff,
        units_normal=units_normal,
        units_offpeak=units_offpeak,
        units_peak=units_peak,
        max_demand=max_demand,
        date_val=reading_date,
        is_non_com=is_non_com,
        reading_status=reading_status,
        assessment_note=assessment_note,
    )
    if "error" in out:
        raise ValueError(out["error"])

    if out["new_amendments"]:
        am = list(rec.amendments or [])
        am.extend(out["new_amendments"])
        rec.amendments = am
    rec.save()

    log = out["log_entry"]
    PrepaidReadingLog.objects.create(
        consumer=rec,
        reading_date=log["Date"],
        previous_reading=log["Prev Reading"],
        current_reading=log["Curr Reading"],
        reading_status=log["Reading Status"],
        units_normal=log["Norm (U)"],
        units_offpeak=log["Off-Pk (U)"],
        units_peak=log["Peak (U)"],
        total_units=log["Total Units"],
        ec_calculation=log["EC Calculation"],
        base_ec=log["Base EC"],
        ec_subsidy=log["EC Subsidy"],
        tod_adj=log["ToD Adj"],
        net_ec=log["Net EC"],
        gross_ed=log["Gross ED"],
        ed_subsidy=log["ED Subsidy"],
        duty=log["Duty"],
        gross_fc=log["Gross FC"],
        fc_subsidy=log["FC Subsidy"],
        fc=log["FC"],
        excess_md=log["Excess MD"],
        inst=log["Inst"],
        recharge_amount=log["Recharge"],
        recharge_cancellation=log["Recharge Cancel"],
        credit_debit_adj=log["Cr/Dr Adj"],
        virtual_vc_adj=log["Virtual VC"],
        current_assessment=log["Current Assessment"],
        total_deducted=log["Total Deducted"],
        wallet_after=log["Wallet"],
        remarks=log["Remarks"],
    )
    PrepaidLedgerEntry.objects.create(
        consumer=rec,
        entry_date=log["Date"],
        description=out["ledger_desc"],
        amount=-out["total_deduction"],
        entry_type="DEBIT",
        running_balance=rec.wallet_balance,
    )
    return log


@transaction.atomic
def apply_prepaid_finance_dcc(
    consumer_id: str,
    *,
    event_type: str,
    amount: float,
    txn_date: str,
    remarks: str = "",
) -> Dict[str, Any]:
    """Post Recharge, Recharge Cancellation, Cr/Dr Adjustment, or Virtual VC into wallet & DCC."""
    amt = float(amount)
    if not math.isfinite(amt) or amt == 0:
        raise ValueError("Transaction amount must be a non-zero finite number.")
    if event_type in ("RECHARGE", "RECHARGE_CANCEL") and amt <= 0:
        raise ValueError("Recharge / cancellation amount must be positive.")

    rec = PrepaidConsumerRecord.objects.select_for_update().get(consumer_id=consumer_id)
    recharge_amt = 0.0
    cancel_amt = 0.0
    cr_dr_adj = 0.0
    virtual_vc = 0.0
    wallet_delta = 0.0
    entry_type = "INFO"

    if event_type == "RECHARGE":
        recharge_amt = amt
        wallet_delta = amt
        entry_type = "CREDIT"
        desc = remarks or "Wallet Recharge"
    elif event_type == "RECHARGE_CANCEL":
        cancel_amt = amt
        wallet_delta = -amt
        entry_type = "DEBIT"
        desc = remarks or "Recharge Cancellation"
    elif event_type == "CR_DR_ADJ":
        cr_dr_adj = amt
        wallet_delta = amt
        entry_type = "CREDIT" if amt > 0 else "DEBIT"
        desc = remarks or ("Credit Adjustment" if amt > 0 else "Debit Adjustment")
    elif event_type == "VIRTUAL_VC":
        virtual_vc = amt
        wallet_delta = amt
        entry_type = "CREDIT" if amt > 0 else "DEBIT"
        desc = remarks or ("Virtual VC Credit" if amt > 0 else "Virtual VC Debit")
    else:
        raise ValueError(f"Unsupported finance event type '{event_type}'.")

    rec.wallet_balance += wallet_delta
    if rec.wallet_balance >= 0 and rec.status == "DISCONNECTED":
        rec.status = "ACTIVE"
        rec.negative_days = 0
        desc += " (Auto-Reconnected)"
    elif rec.wallet_balance >= 0 and rec.negative_days > 0:
        rec.negative_days = 0
    rec.save()

    total_deduction = round(-wallet_delta, 2)
    log_row = PrepaidReadingLog.objects.create(
        consumer=rec,
        reading_date=txn_date,
        previous_reading=rec.last_reading,
        current_reading=rec.last_reading,
        reading_status=event_type,
        ec_calculation=desc,
        recharge_amount=round(recharge_amt, 2),
        recharge_cancellation=round(cancel_amt, 2),
        credit_debit_adj=round(cr_dr_adj, 2),
        virtual_vc_adj=round(virtual_vc, 2),
        current_assessment=0.0,
        total_deducted=total_deduction,
        wallet_after=round(rec.wallet_balance, 2),
        remarks=desc,
    )
    PrepaidLedgerEntry.objects.create(
        consumer=rec,
        entry_date=txn_date,
        description=desc,
        amount=wallet_delta,
        entry_type=entry_type,
        running_balance=rec.wallet_balance,
    )
    return log_row.as_log_dict()


@transaction.atomic
def process_prepaid_recharge(consumer_id: str, amount: float) -> float:
    amount = float(amount)
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Recharge amount must be a positive finite number.")
    rec = PrepaidConsumerRecord.objects.select_for_update().get(consumer_id=consumer_id)
    rec.wallet_balance += amount
    remarks = "Wallet Recharge"
    if rec.wallet_balance >= 0 and rec.status == "DISCONNECTED":
        rec.status = "ACTIVE"
        rec.negative_days = 0
        remarks += " (Auto-Reconnected)"
        am = list(rec.amendments or [])
        am.append(
            {
                "Date": datetime.now().strftime("%Y-%m-%d"),
                "Type": "Status",
                "Details": "DISCONNECTED -> ACTIVE",
            }
        )
        rec.amendments = am
    elif rec.wallet_balance >= 0 and rec.negative_days > 0:
        rec.negative_days = 0
        remarks += " (Warning Reset)"
    rec.save()
    PrepaidReadingLog.objects.create(
        consumer=rec,
        reading_date=str(date.today()),
        previous_reading=rec.last_reading,
        current_reading=rec.last_reading,
        reading_status="RECHARGE",
        ec_calculation=remarks,
        recharge_amount=round(amount, 2),
        total_deducted=round(-amount, 2),
        wallet_after=round(rec.wallet_balance, 2),
        remarks=remarks,
    )
    PrepaidLedgerEntry.objects.create(
        consumer=rec,
        entry_date=str(date.today()),
        description=remarks,
        amount=amount,
        entry_type="CREDIT",
        running_balance=rec.wallet_balance,
    )
    return rec.wallet_balance


@transaction.atomic
def process_prepaid_arrear_payment(
    consumer_id: str, amount: float, recovery_days: int
) -> float:
    amount = float(amount)
    recovery_days = int(recovery_days)
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Arrear payment must be a positive finite number.")
    if recovery_days <= 0:
        raise ValueError("Recovery period must be at least one day.")
    rec = PrepaidConsumerRecord.objects.select_for_update().get(consumer_id=consumer_id)
    if rec.arrear_balance <= 0:
        raise ValueError("There is no outstanding arrear to pay.")
    paid = min(amount, rec.arrear_balance)
    rec.arrear_balance -= paid
    if rec.arrear_balance > 0:
        rec.installment_daily = round(rec.arrear_balance / recovery_days, 2)
        rec.installment_recovery_days = recovery_days
    else:
        rec.installment_daily = 0.0
        rec.installment_recovery_days = 0
    rec.save()
    PrepaidLedgerEntry.objects.create(
        consumer=rec,
        entry_date=str(date.today()),
        description="Arrear Payment Received",
        amount=0.0,
        entry_type="INFO",
        running_balance=rec.wallet_balance,
    )
    return paid


@transaction.atomic
def settle_prepaid_month(consumer_id: str) -> Dict[str, Any]:
    rec = PrepaidConsumerRecord.objects.select_for_update().get(consumer_id=consumer_id)
    month_str = rec.current_billing_month
    if PrepaidSettlementRecord.objects.filter(consumer=rec, month=month_str).exists():
        raise ValueError(f"Settlement for {month_str} already posted.")

    tariff = get_tariff_dict(rec.category_id)
    logs = [
        l.as_log_dict()
        for l in rec.readings.filter(reading_date__startswith=month_str)
    ]
    res = compute_prepaid_monthly_settlement(rec, tariff, logs)
    rec.save()

    adj = res["adjustment"]
    if adj != 0:
        PrepaidLedgerEntry.objects.create(
            consumer=rec,
            entry_date=str(date.today()),
            description=f"Monthly True-Up Adj ({month_str})",
            amount=-adj,
            entry_type="DEBIT" if adj > 0 else "CREDIT",
            running_balance=rec.wallet_balance,
        )
    PrepaidLedgerEntry.objects.create(
        consumer=rec,
        entry_date=str(date.today()),
        description=f"INVOICE POSTED: {month_str} | Units: {res['units']} | Total Bill: Rs.{round(res['shadow_bill'], 2)}",
        amount=0.0,
        entry_type="INVOICE",
        running_balance=rec.wallet_balance,
    )
    PrepaidSettlementRecord.objects.create(consumer=rec, month=month_str, payload=res)
    return res


@transaction.atomic
def seed_demo_portfolio() -> Dict[str, int]:
    """Populate realistic SolarNet 360 & Prepaid demo accounts for product review."""
    ensure_default_tariffs()
    created_solar = 0
    created_prepaid = 0

    if not SolarConsumerRecord.objects.filter(consumer_id="SOL-100245").exists():
        sc = SolarConsumerRecord.objects.create(
            consumer_id="SOL-100245",
            meter_number="SM-NET-5KW-01",
            solar_connection_flag=True,
            tariff_category="RES-101",
            solar_commissioning_date="2026-01-15",
            billing_cycle="2026-12",
            sanctioned_load_kw=5.0,
            solar_capacity_kw=5.0,
            last_import_cumulative_kwh=1000.0,
            last_export_cumulative_kwh=500.0,
            energy_credit_balance_kwh=0.0,
            name="Aarav Sharma",
            address="Sector 4, Zone North",
        )
        demo_days = [
            ("2026-12-01", 1012.0, 518.0),  # +12 imp, +18 exp -> credit 6
            ("2026-12-02", 1027.0, 528.0),  # +15 imp, +10 exp -> credit 1
            ("2026-12-03", 1035.0, 542.0),  # +8 imp, +14 exp  -> credit 7
            ("2026-12-04", 1055.0, 554.0),  # +20 imp, +12 exp -> credit 0, billable 1
        ]
        for d_str, imp_c, exp_c in demo_days:
            submit_solar_daily_reading(
                sc.consumer_id,
                reading_date=d_str,
                source_type="CUMULATIVE_DELTA",
                meter_status="OK",
                import_cumulative_kwh=imp_c,
                export_cumulative_kwh=exp_c,
                max_demand_kw=3.4,
            )
        created_solar = 1

    if not PrepaidConsumerRecord.objects.filter(consumer_id="PRE-KNO-001").exists():
        prec = migrate_postpaid_consumer(
            old_acc="KNO-001",
            name="Priya Verma",
            address="Avenue 12, Zone East",
            category_id="RES-101",
            old_arrear=1200.0,
            security_dep=1000.0,
            load_kw=2.0,
            prev_r=400.0,
            mig_r=450.0,
            mig_date=date(2026, 12, 1),
            dps_principal=1500.0,
            prior_due_date=date(2026, 10, 15),
        )
        process_prepaid_recharge(prec.consumer_id, 600.0)
        post_prepaid_daily_dcc(
            prec.consumer_id,
            reading_date="2026-12-02",
            units_normal=3.5,
            units_offpeak=4.0,
            units_peak=2.5,
            max_demand=1.8,
        )
        post_prepaid_daily_dcc(
            prec.consumer_id,
            reading_date="2026-12-03",
            units_normal=4.0,
            units_offpeak=5.0,
            units_peak=3.0,
            max_demand=2.2,
        )
        created_prepaid = 1

    return {"solar_created": created_solar, "prepaid_created": created_prepaid}
