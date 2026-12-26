"""SolarNet 360: Monthly Regulatory Settlement Engine (Layer 2).

Applies approved monthly billing-period rules, carry-forward energy credits,
monthly telescopic slabs, fixed/demand charges, electricity duty, and
reconciliation against daily provisional accounting statements.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from billing.solar_daily import (
    ACTIVE_READING_STATUSES,
    NON_CONSUMPTION_EVENT_STATUSES,
    calculate_solar_slab_charge,
    normalize_tariff_config,
)
from models.solar import (
    SolarConsumer,
    SolarDailyBill,
    SolarDailyEnergyRecord,
    SolarEnergyLedgerEntry,
    SolarMonthlySettlement,
)


def _next_billing_period(billing_period: str) -> str:
    year_str, month_str = billing_period.split("-")
    year, month = int(year_str), int(month_str)
    if month == 12:
        return f"{year + 1:04d}-01"
    return f"{year:04d}-{month + 1:02d}"


def _as_record_dict(item: Any) -> Dict[str, Any]:
    if isinstance(item, dict):
        return item
    if hasattr(item, "as_dict"):
        return item.as_dict()
    return vars(item)


class SolarMonthlySettlementEngine:
    """Layer 2 monthly regulatory settlement for solar net-metering consumers."""

    def settle(
        self,
        consumer: SolarConsumer,
        tariff: Any,
        billing_period: str,
        energy_records: List[SolarDailyEnergyRecord | Dict[str, Any]],
        ledger_entries: Optional[List[SolarEnergyLedgerEntry | Dict[str, Any]]] = None,
        daily_bills: Optional[List[SolarDailyBill | Dict[str, Any]]] = None,
        *,
        opening_carry_forward_credit_kwh: Optional[float] = None,
        recorded_max_demand_kw: float = 0.0,
        is_demand_tariff: bool = False,
        advance_cycle: bool = True,
    ) -> Dict[str, Any]:
        if not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", billing_period):
            raise ValueError("billing_period must be in YYYY-MM format.")

        t_cfg = normalize_tariff_config(tariff)
        rec_dicts = [_as_record_dict(r) for r in energy_records]
        month_records = [
            r
            for r in rec_dicts
            if r.get("consumer_id") == consumer.consumer_id
            and str(r.get("reading_date", "")).startswith(billing_period)
        ]

        verified_records = [
            r for r in month_records if r.get("reading_status") in ACTIVE_READING_STATUSES
        ]
        missing_dates = sorted(
            {
                str(r.get("reading_date"))
                for r in month_records
                if r.get("reading_status") in NON_CONSUMPTION_EVENT_STATUSES
            }
        )
        anomaly_dates = sorted(
            {
                str(r.get("reading_date"))
                for r in month_records
                if r.get("reading_status") in {"RESET_DETECTED", "ABNORMAL_DELTA"}
            }
        )

        total_import = round(
            sum(float(r.get("import_kwh") or 0.0) for r in verified_records), 4
        )
        total_export = round(
            sum(float(r.get("export_kwh") or 0.0) for r in verified_records), 4
        )

        # Determine opening carry-forward credit into this billing period
        if opening_carry_forward_credit_kwh is not None:
            opening_credit = round(float(opening_carry_forward_credit_kwh), 4)
        else:
            ledger_dicts = [_as_record_dict(e) for e in (ledger_entries or [])]
            month_ledger = [
                e
                for e in ledger_dicts
                if e.get("consumer_id") == consumer.consumer_id
                and e.get("billing_period") == billing_period
                and e.get("transaction_status") in {"POSTED", "REPLACEMENT"}
            ]
            if month_ledger:
                opening_credit = round(float(month_ledger[0].get("opening_credit", 0.0)), 4)
            else:
                opening_credit = round(float(consumer.energy_credit_balance_kwh), 4)

        gross_available_credit = round(opening_credit + total_export, 4)
        net_billed_units = round(max(0.0, total_import - gross_available_credit), 4)
        closing_credit = round(max(0.0, gross_available_credit - total_import), 4)

        # Regulatory monthly energy charges on net billed units (telescopic slabs)
        gross_energy_charge, slab_breakup = calculate_solar_slab_charge(
            net_billed_units, t_cfg["slabs"]
        )
        subsidy = min(
            gross_energy_charge, round(net_billed_units * t_cfg["subsidy_rate"], 4)
        )
        net_energy_charge = round(max(0.0, gross_energy_charge - subsidy), 2)

        # Fixed, demand, and duty calculated per approved monthly rules
        fixed_charge = round(t_cfg["fixed_charge"], 2)
        demand_charge = 0.0
        if is_demand_tariff:
            billing_demand_kw = max(
                float(recorded_max_demand_kw), 0.75 * float(consumer.sanctioned_load_kw)
            )
            demand_charge = round(billing_demand_kw * t_cfg["demand_rate"], 2)
        elif recorded_max_demand_kw > consumer.sanctioned_load_kw:
            excess_kw = float(recorded_max_demand_kw) - float(consumer.sanctioned_load_kw)
            demand_charge = round(
                excess_kw * t_cfg["demand_rate"] * t_cfg["excess_demand_multiplier"], 2
            )

        electricity_duty = round(
            (net_energy_charge + fixed_charge) * t_cfg["duty_rate"], 2
        )
        total_regulatory_bill = round(
            net_energy_charge + fixed_charge + demand_charge + electricity_duty, 2
        )

        # Reconcile against daily provisional bills for active (non-reversed) records
        active_record_ids = {r.get("record_id") for r in verified_records}
        active_dates = {r.get("reading_date") for r in verified_records}
        bill_dicts = [_as_record_dict(b) for b in (daily_bills or [])]
        month_bills = [
            b
            for b in bill_dicts
            if b.get("consumer_id") == consumer.consumer_id
            and b.get("billing_period") == billing_period
            and b.get("reading_date") in active_dates
        ]
        # Keep only the latest daily bill per date in case of correction replacement
        latest_bill_by_date: Dict[str, Dict[str, Any]] = {}
        for b in month_bills:
            latest_bill_by_date[str(b.get("reading_date"))] = b

        provisional_energy_total = round(
            sum(
                float(b.get("provisional_payable_energy_only", 0.0))
                for b in latest_bill_by_date.values()
            ),
            2,
        )
        provisional_estimated_total = round(
            sum(
                float(b.get("provisional_total_estimated", 0.0))
                for b in latest_bill_by_date.values()
            ),
            2,
        )
        reconciliation_variance = round(
            total_regulatory_bill - provisional_estimated_total, 2
        )

        next_period = _next_billing_period(billing_period)
        if advance_cycle:
            consumer.billing_cycle = next_period
            consumer.energy_credit_balance_kwh = closing_credit

        settlement = SolarMonthlySettlement(
            consumer_id=consumer.consumer_id,
            billing_period=billing_period,
            total_import_kwh=total_import,
            total_export_kwh=total_export,
            opening_carry_forward_credit_kwh=opening_credit,
            gross_available_credit_kwh=gross_available_credit,
            net_billed_units_kwh=net_billed_units,
            closing_carry_forward_credit_kwh=closing_credit,
            verified_reading_days=len(active_record_ids),
            missing_reading_dates=missing_dates,
            anomaly_reading_dates=anomaly_dates,
            gross_energy_charge=round(gross_energy_charge, 2),
            subsidy=round(subsidy, 2),
            net_energy_charge=net_energy_charge,
            fixed_charge=fixed_charge,
            demand_charge=demand_charge,
            electricity_duty=electricity_duty,
            total_regulatory_bill=total_regulatory_bill,
            provisional_daily_energy_total=provisional_energy_total,
            provisional_daily_estimated_total=provisional_estimated_total,
            reconciliation_variance=reconciliation_variance,
            slab_breakup=slab_breakup,
            next_billing_period=next_period,
        )
        return settlement.as_dict()
