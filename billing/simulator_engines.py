"""Pure-Python billing & utility assessment engines shared across Django and Streamlit."""

from __future__ import annotations

import calendar
import math
import random
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_TARIFF_CATEGORIES: Dict[str, Dict[str, Any]] = {
    "RES-101": {
        "cat_id": "RES-101",
        "name": "Residential Standard",
        "fixed_charge": 140.0,
        "fc_subsidy_rate": 0.15,
        "demand_rate": 220.0,
        "subsidy_rate": 0.85,
        "duty_rate": 0.06,
        "ed_subsidy_rate": 0.25,
        "tod_peak_surcharge": 0.15,
        "tod_offpeak_rebate": 0.20,
        "slabs": [
            {"Upto KWh": 50, "Rate (₹)": 3.45},
            {"Upto KWh": 150, "Rate (₹)": 4.25},
            {"Upto KWh": 999999, "Rate (₹)": 5.10},
        ],
    },
    "COM-201": {
        "cat_id": "COM-201",
        "name": "Commercial General",
        "fixed_charge": 280.0,
        "fc_subsidy_rate": 0.00,
        "demand_rate": 380.0,
        "subsidy_rate": 0.00,
        "duty_rate": 0.08,
        "ed_subsidy_rate": 0.00,
        "tod_peak_surcharge": 0.20,
        "tod_offpeak_rebate": 0.15,
        "slabs": [
            {"Upto KWh": 100, "Rate (₹)": 5.80},
            {"Upto KWh": 999999, "Rate (₹)": 6.95},
        ],
    },
    "AGR-301": {
        "cat_id": "AGR-301",
        "name": "Agricultural Pump",
        "fixed_charge": 95.0,
        "fc_subsidy_rate": 0.20,
        "demand_rate": 160.0,
        "subsidy_rate": 1.20,
        "duty_rate": 0.04,
        "ed_subsidy_rate": 0.50,
        "tod_peak_surcharge": 0.10,
        "tod_offpeak_rebate": 0.25,
        "slabs": [
            {"Upto KWh": 100, "Rate (₹)": 2.75},
            {"Upto KWh": 999999, "Rate (₹)": 3.30},
        ],
    },
    "IND-401": {
        "cat_id": "IND-401",
        "name": "Industrial Power",
        "fixed_charge": 420.0,
        "fc_subsidy_rate": 0.00,
        "demand_rate": 460.0,
        "subsidy_rate": 0.00,
        "duty_rate": 0.09,
        "ed_subsidy_rate": 0.00,
        "tod_peak_surcharge": 0.22,
        "tod_offpeak_rebate": 0.18,
        "slabs": [
            {"Upto KWh": 250, "Rate (₹)": 6.40},
            {"Upto KWh": 999999, "Rate (₹)": 7.35},
        ],
    },
}

GRID_CATEGORY_TO_TARIFF: Dict[str, str] = {
    "Residential": "RES-101",
    "Commercial": "COM-201",
    "Agricultural": "AGR-301",
    "Industrial": "IND-401",
}


def generate_random_tariff(cat_id: Optional[str] = None, name: Optional[str] = None) -> Dict[str, Any]:
    """Generate a synthetic tariff master with randomized rates and subsidies."""
    suffix = random.randint(500, 999)
    code = (cat_id or f"TRF-{suffix}").strip().upper()
    label = (name or f"Custom Tariff {suffix}").strip()
    r1 = round(random.uniform(2.8, 4.8), 2)
    r2 = round(r1 + random.uniform(0.6, 1.4), 2)
    r3 = round(r2 + random.uniform(0.5, 1.5), 2)
    return {
        "cat_id": code,
        "name": label,
        "fixed_charge": round(random.uniform(100.0, 400.0), 2),
        "fc_subsidy_rate": round(random.choice([0.0, 0.1, 0.15, 0.2]), 2),
        "demand_rate": round(random.uniform(180.0, 450.0), 2),
        "subsidy_rate": round(random.choice([0.0, 0.5, 0.85, 1.1]), 2),
        "duty_rate": round(random.uniform(0.04, 0.09), 2),
        "ed_subsidy_rate": round(random.choice([0.0, 0.15, 0.25]), 2),
        "tod_peak_surcharge": round(random.uniform(0.10, 0.25), 2),
        "tod_offpeak_rebate": round(random.uniform(0.15, 0.25), 2),
        "slabs": [
            {"Upto KWh": 75, "Rate (₹)": r1},
            {"Upto KWh": 200, "Rate (₹)": r2},
            {"Upto KWh": 999999, "Rate (₹)": r3},
        ],
    }


class SlabEngine:
    @staticmethod
    def calculate_energy_charge_with_breakdown(
        units: float, slabs: List[Dict[str, Any]]
    ) -> Tuple[float, List[Dict[str, Any]]]:
        units = float(units)
        if not math.isfinite(units) or units < 0:
            raise ValueError("Units must be a non-negative finite number.")
        if not slabs:
            raise ValueError("At least one tariff slab is required.")
        sorted_slabs = sorted(slabs, key=lambda x: x["Upto KWh"])
        charge = 0.0
        remaining_units = units
        prev_limit = 0
        breakdown: List[Dict[str, Any]] = []

        for slab in sorted_slabs:
            slab_size = slab["Upto KWh"] - prev_limit
            if remaining_units <= 0:
                break
            units_in_slab = min(remaining_units, slab_size)
            cost = units_in_slab * slab["Rate (₹)"]
            charge += cost

            upper_label = "Above" if slab["Upto KWh"] > 90000 else f"{slab['Upto KWh']}"
            breakdown.append(
                {
                    "desc": f"{prev_limit + 1}-{upper_label} ({units_in_slab:g}u @ Rs.{slab['Rate (₹)']})",
                    "charge": cost,
                }
            )
            remaining_units -= units_in_slab
            prev_limit = slab["Upto KWh"]

        return charge, breakdown


class MeterAssessmentEngine:
    """Energy assessment for a non-functional or defective meter."""

    @staticmethod
    def assess_defective_meter(
        history_units: float,
        history_months: int,
        outage_days: int,
        previously_billed_units: float = 0,
        check_meter_units: Optional[float] = None,
        monthly_minimum_units: float = 0,
    ) -> Dict[str, Any]:
        vals = (history_units, outage_days, previously_billed_units, monthly_minimum_units)
        if any(not math.isfinite(float(v)) or float(v) < 0 for v in vals):
            raise ValueError("Meter assessment values must be non-negative and finite.")
        if history_months not in tuple(range(1, 13)):
            raise ValueError("History period must be between 1 and 12 months.")
        if history_months < 12:
            basis = "Actual functional history (under 12 months)"
        else:
            basis = "Average consumption over previous 12 months"
        if check_meter_units is not None:
            if not math.isfinite(float(check_meter_units)) or float(check_meter_units) < 0:
                raise ValueError("Check-meter units must be non-negative and finite.")
            assessed = float(check_meter_units)
            basis = "Available check-meter reading"
        else:
            monthly_average = float(history_units) / history_months
            assessed = max(
                monthly_average * float(outage_days) / 30.0,
                float(monthly_minimum_units) * float(outage_days) / 30.0,
            )
        adjustment = assessed - float(previously_billed_units)
        return {
            "basis": basis,
            "assessed_units": round(assessed, 2),
            "previously_billed_units": float(previously_billed_units),
            "adjustment_units": round(adjustment, 2),
            "monthly_average": round(float(history_units) / history_months, 2),
        }


class LFDHEngine:
    """L x F x D x H unauthorized-use assessment; never a defective-meter fallback."""

    FACTORS = {
        "Domestic power": 0.30,
        "Agriculture": 0.30,
        "Non-domestic": 0.50,
        "LT industrial": 0.50,
        "High tension": 0.75,
        "Other listed category": 0.50,
    }

    @staticmethod
    def assess(load_kw: float, factor: float, days: int, hours_per_day: float) -> float:
        if any(
            not math.isfinite(float(v)) or float(v) < 0
            for v in (load_kw, factor, days, hours_per_day)
        ):
            raise ValueError("LFDH inputs must be non-negative and finite.")
        return round(float(load_kw) * float(factor) * float(days) * float(hours_per_day), 2)


class DPSEngine:
    """Estimate Delayed Payment Surcharge (DPS) on an unpaid bill principal."""

    @staticmethod
    def calculate(
        principal: float,
        due_date: Any,
        as_of_date: Any,
        rate: float = 0.015,
        grace_days: int = 10,
    ) -> Dict[str, Any]:
        if not math.isfinite(float(principal)) or float(principal) < 0:
            raise ValueError("Outstanding bill principal must be non-negative and finite.")
        elapsed_days = (as_of_date - due_date).days
        if elapsed_days <= grace_days:
            return {"months": 0, "dps": 0.0}
        months = math.ceil(elapsed_days / 30)
        return {"months": months, "dps": round(float(principal) * float(rate) * months, 2)}


class DemandAssessmentEngine:
    """Demand billing rule for demand-based tariffs with a 75% contract-demand floor."""

    @staticmethod
    def billing_demand(recorded_md_kw: float, contract_demand_kw: float) -> Dict[str, float]:
        if any(
            not math.isfinite(float(v)) or float(v) < 0
            for v in (recorded_md_kw, contract_demand_kw)
        ):
            raise ValueError("Demand values must be non-negative and finite.")
        floor = 0.75 * float(contract_demand_kw)
        return {
            "billing_demand_kw": max(float(recorded_md_kw), floor),
            "75pct_floor_kw": floor,
        }


def compute_migration_opening(
    old_acc: str,
    old_arrear: float,
    security_dep: float,
    load: float,
    prev_r: float,
    mig_r: float,
    mig_date: Any,
    tariff: Dict[str, Any],
    recovery_days: int = 365,
) -> Dict[str, Any]:
    """Pure Normal-to-Smart migration calculation."""
    values = {
        "Old arrears": old_arrear,
        "Security deposit": security_dep,
        "Load": load,
        "Previous reading": prev_r,
        "Migration reading": mig_r,
    }
    for label, value in values.items():
        if not math.isfinite(float(value)) or float(value) < 0:
            raise ValueError(f"{label} must be a non-negative finite number.")
    if float(mig_r) < float(prev_r):
        raise ValueError("Migration reading cannot be below the previous billed reading.")
    if int(recovery_days) <= 0:
        raise ValueError("Recovery period must be at least one day.")

    unbilled_units = max(0.0, float(mig_r) - float(prev_r))
    gross_ec, slab_breakdown = SlabEngine.calculate_energy_charge_with_breakdown(
        unbilled_units, tariff["slabs"]
    )
    subsidy = min(gross_ec, unbilled_units * tariff.get("subsidy_rate", 0.0))
    net_ec = max(0.0, gross_ec - subsidy)
    fc = tariff["fixed_charge"] * (1.0 - tariff.get("fc_subsidy_rate", 0.0))
    gross_ed = (net_ec + fc) * tariff["duty_rate"]
    duty = max(0.0, gross_ed * (1.0 - tariff.get("ed_subsidy_rate", 0.0)))
    total_unbilled = net_ec + fc + duty
    total_debt = float(old_arrear) + total_unbilled

    net_balance = total_debt - float(security_dep)
    new_wallet = abs(net_balance) if net_balance < 0 else 0.0
    new_arrear = net_balance if net_balance > 0 else 0.0
    inst_amt = round(new_arrear / recovery_days, 2) if new_arrear > 0 else 0.0

    return {
        "consumer_id": f"PRE-{old_acc}",
        "unbilled_units": unbilled_units,
        "new_wallet": new_wallet,
        "new_arrear": new_arrear,
        "installment": {"daily": inst_amt, "recovery_days": recovery_days},
        "start_month": mig_date.strftime("%Y-%m"),
        "total_unbilled": total_unbilled,
        "pdf_details": {
            "prev_r": prev_r,
            "mig_r": mig_r,
            "mig_date": str(mig_date),
            "units": unbilled_units,
            "slab_breakdown": slab_breakdown,
            "gross_ec": gross_ec,
            "subsidy": subsidy,
            "fc": fc,
            "duty": duty,
            "total_unbilled": total_unbilled,
            "old_arrear": old_arrear,
            "sec_dep": security_dep,
            "rec_days": recovery_days,
        },
    }


def compute_prepaid_daily_dcc(
    consumer: Any,
    tariff: Dict[str, Any],
    units_normal: float,
    units_offpeak: float,
    units_peak: float,
    max_demand: float,
    date_val: Any,
    is_meter_change: bool = False,
    is_non_com: bool = False,
    reading_status: Optional[str] = None,
    assessment_note: str = "",
) -> Dict[str, Any]:
    """Pure prepaid daily DCC calculation with full EC/ED/FC subsidies, installments, and D&R."""
    for label, value in (
        ("Normal units", units_normal),
        ("Off-peak units", units_offpeak),
        ("Peak units", units_peak),
        ("Maximum demand", max_demand),
    ):
        if not math.isfinite(float(value)) or float(value) < 0:
            return {"error": f"{label} must be a non-negative finite number."}

    units_normal, units_offpeak, units_peak, max_demand = map(
        float, (units_normal, units_offpeak, units_peak, max_demand)
    )
    if not tariff:
        return {"error": "Invalid Tariff Category"}

    date_str = str(date_val)
    dt = datetime.strptime(date_str, "%Y-%m-%d") if isinstance(date_val, str) else date_val
    read_month = dt.strftime("%Y-%m")

    if read_month < consumer.current_billing_month:
        return {
            "error": f"Locked: Cannot post readings to {read_month}. Month is already settled."
        }

    remarks: List[str] = []
    days_in_month = calendar.monthrange(dt.year, dt.month)[1]
    prev_reading = round(float(getattr(consumer, "last_reading", 0.0)), 2)

    gross_fc = tariff["fixed_charge"] / days_in_month
    fc_subsidy = gross_fc * tariff.get("fc_subsidy_rate", 0.0)
    net_fc = max(0.0, gross_fc - fc_subsidy)

    if is_non_com:
        units_consumed = 0.0
        curr_reading = prev_reading
        gross_ec, ec_subsidy, net_ec, penalty, tod_adj = 0.0, 0.0, 0.0, 0.0, 0.0
        ec_calc_desc = "Non-Com: 0.00 kWh (No energy charge)"
        gross_ed = net_fc * tariff.get("duty_rate", 0.0)
        ed_subsidy = gross_ed * tariff.get("ed_subsidy_rate", 0.0)
        net_ed = max(0.0, gross_ed - ed_subsidy)
        r_status = reading_status or "NON_COM"
        remarks.append(f"Non-Com (Reading unavailable; retained {prev_reading:.2f} kWh)")
    else:
        units_consumed = round(units_normal + units_offpeak + units_peak, 2)
        curr_reading = prev_reading if is_meter_change else round(prev_reading + units_consumed, 2)
        base_ec, slab_breakup = SlabEngine.calculate_energy_charge_with_breakdown(
            units_consumed, tariff["slabs"]
        )
        base_rate = min(tariff["slabs"], key=lambda x: x["Rate (₹)"])["Rate (₹)"]
        tod_rebate_amt = units_offpeak * base_rate * tariff.get("tod_offpeak_rebate", 0.20)
        tod_surcharge_amt = units_peak * base_rate * tariff.get("tod_peak_surcharge", 0.10)
        tod_adj = tod_surcharge_amt - tod_rebate_amt

        gross_ec = max(0.0, base_ec + tod_adj)
        slab_txt = " + ".join(b["desc"] for b in slab_breakup) if slab_breakup else "0u"
        if tod_adj != 0:
            ec_calc_desc = f"{slab_txt} | ToD {tod_adj:+.2f} = Rs.{gross_ec:.2f}"
        else:
            ec_calc_desc = f"{slab_txt} = Rs.{gross_ec:.2f}"

        if tod_adj > 0:
            remarks.append(f"ToD Surcharge: +Rs.{tod_adj:.2f}")
        elif tod_adj < 0:
            remarks.append(f"ToD Rebate: -Rs.{abs(tod_adj):.2f}")

        ec_subsidy = min(gross_ec, units_consumed * tariff.get("subsidy_rate", 0.0))
        net_ec = max(0.0, gross_ec - ec_subsidy)

        gross_ed = (net_ec + net_fc) * tariff.get("duty_rate", 0.0)
        ed_subsidy = gross_ed * tariff.get("ed_subsidy_rate", 0.0)
        net_ed = max(0.0, gross_ed - ed_subsidy)

        penalty = 0.0
        if max_demand > consumer.load_kw:
            excess = max_demand - consumer.load_kw
            penalty = excess * tariff["demand_rate"] * 1.5 / days_in_month
            remarks.append(f"Excess Load (+{excess:g}kW)")

        r_status = reading_status or "OK"
        if assessment_note:
            remarks.append(assessment_note)

    inst = 0.0
    if consumer.arrear_balance > 0:
        inst_daily = (
            consumer.installment.get("daily", 0)
            if isinstance(getattr(consumer, "installment", None), dict)
            else getattr(consumer, "installment_daily", 0)
        )
        inst = min(inst_daily, consumer.arrear_balance)
        if inst == consumer.arrear_balance and inst > 0:
            remarks.append("Arrear Cleared!")

    current_assessment = net_ec + net_ed + net_fc + penalty
    total_deduction = current_assessment + inst

    consumer.wallet_balance -= total_deduction
    consumer.arrear_balance -= inst
    if not is_meter_change and not is_non_com:
        consumer.last_reading = curr_reading

    new_amendments = []
    if consumer.wallet_balance < 0:
        consumer.negative_days += 1
        if consumer.negative_days == 1:
            remarks.append("SMS: 1st Negative Alert")
        elif consumer.negative_days == 2:
            remarks.append("SMS: 2nd Negative Alert")
        elif consumer.negative_days == 3:
            remarks.append("SMS: Pre-Disconnection Notice")
        elif consumer.negative_days >= 4:
            consumer.status = "DISCONNECTED"
            remarks.append("ACTION: Power Disconnected")
            new_amendments.append(
                {"Date": date_str, "Type": "Status", "Details": "ACTIVE -> DISCONNECTED"}
            )

    desc = "Daily Charge Collection (DCC)" if not is_meter_change else "Meter Changeout Final Bill"
    if not remarks:
        remarks.append(f"Reading {r_status}: {prev_reading:.2f} -> {curr_reading:.2f} ({units_consumed:g} kWh)")

    log_entry = {
        "Date": date_str,
        "Consumer ID": consumer.consumer_id,
        "Prev Reading": prev_reading,
        "Curr Reading": curr_reading,
        "Reading Status": r_status,
        "Norm (U)": units_normal,
        "Off-Pk (U)": units_offpeak,
        "Peak (U)": units_peak,
        "Total Units": units_consumed,
        "EC Calculation": ec_calc_desc,
        "Base EC": round(gross_ec, 2),
        "EC Subsidy": round(ec_subsidy, 2),
        "ToD Adj": round(tod_adj, 2),
        "Net EC": round(net_ec, 2),
        "Gross ED": round(gross_ed, 2),
        "ED Subsidy": round(ed_subsidy, 2),
        "Duty": round(net_ed, 2),
        "Gross FC": round(gross_fc, 2),
        "FC Subsidy": round(fc_subsidy, 2),
        "FC": round(net_fc, 2),
        "Excess MD": round(penalty, 2),
        "Inst": round(inst, 2),
        "Recharge": 0.0,
        "Recharge Cancel": 0.0,
        "Cr/Dr Adj": 0.0,
        "Virtual VC": 0.0,
        "Current Assessment": round(current_assessment, 2),
        "Total Deducted": round(total_deduction, 2),
        "Wallet": round(consumer.wallet_balance, 2),
        "Remarks": "; ".join(remarks),
    }
    return {
        "log_entry": log_entry,
        "ledger_desc": desc,
        "total_deduction": total_deduction,
        "new_amendments": new_amendments,
    }


def compute_prepaid_monthly_settlement(
    consumer: Any, tariff: Dict[str, Any], logs: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Pure monthly true-up shadow bill calculation for prepaid consumers."""
    month_str = consumer.current_billing_month
    total_units = sum(l["Total Units"] for l in logs) if logs else 0.0
    total_norm = sum(l["Norm (U)"] for l in logs) if logs else 0.0
    total_offpeak = sum(l["Off-Pk (U)"] for l in logs) if logs else 0.0
    total_peak = sum(l["Peak (U)"] for l in logs) if logs else 0.0
    total_tod_adj = sum(l["ToD Adj"] for l in logs) if logs else 0.0
    total_inst = sum(l["Inst"] for l in logs) if logs else 0.0

    gross_ec, _ = SlabEngine.calculate_energy_charge_with_breakdown(total_units, tariff["slabs"])
    gross_ec += total_tod_adj
    total_subsidy = min(gross_ec, total_units * tariff.get("subsidy_rate", 0.0))
    net_ec = max(0.0, gross_ec - total_subsidy)
    fixed_charge = tariff["fixed_charge"] * (1.0 - tariff.get("fc_subsidy_rate", 0.0))
    gross_ed = (net_ec + fixed_charge) * tariff["duty_rate"]
    duty = max(0.0, gross_ed * (1.0 - tariff.get("ed_subsidy_rate", 0.0)))
    shadow_bill = net_ec + fixed_charge + duty

    daily_energy = sum(l["Net EC"] for l in logs) if logs else 0.0
    daily_fc = sum(l["FC"] for l in logs) if logs else 0.0
    daily_duty = sum(l["Duty"] for l in logs) if logs else 0.0
    daily_deducted = daily_energy + daily_fc + daily_duty
    adjustment = shadow_bill - daily_deducted

    status = "SUCCESS"
    if adjustment != 0:
        consumer.wallet_balance -= adjustment
        status = "SUCCESS" if consumer.wallet_balance >= 0 else "DEFICIT"

    y, m = map(int, month_str.split("-"))
    next_m = 1 if m == 12 else m + 1
    next_y = y + 1 if next_m == 1 else y
    consumer.current_billing_month = f"{next_y:04d}-{next_m:02d}"

    return {
        "month": month_str,
        "consumer_id": consumer.consumer_id,
        "units": total_units,
        "total_norm": total_norm,
        "total_offpeak": total_offpeak,
        "total_peak": total_peak,
        "gross_ec": gross_ec,
        "subsidy": total_subsidy,
        "net_ec": net_ec,
        "fc": fixed_charge,
        "duty": duty,
        "shadow_bill": shadow_bill,
        "daily_energy": daily_energy,
        "daily_fc": daily_fc,
        "daily_duty": daily_duty,
        "daily_deducted": daily_deducted,
        "total_inst": total_inst,
        "adjustment": adjustment,
        "status": status,
        "next_billing_month": consumer.current_billing_month,
    }


def assess_defective_daily_units(
    *,
    days_in_month: int = 30,
    billing_days: int = 1,
    six_month_total_units: Optional[float] = None,
    prev_month_units: Optional[float] = None,
    annual_reference_units: Optional[float] = None,
) -> Dict[str, Any]:
    """3-tier defective meter assessment fallback for Prepaid and Postpaid consumers."""
    if days_in_month <= 0 or billing_days <= 0:
        raise ValueError("days_in_month and billing_days must be positive.")

    def _valid_pos(val: Optional[float]) -> Optional[float]:
        if val is None:
            return None
        f = float(val)
        if not math.isfinite(f) or f < 0:
            raise ValueError("Assessment reading values must be non-negative and finite.")
        return f if f > 0 else None

    s6 = _valid_pos(six_month_total_units)
    pm = _valid_pos(prev_month_units)
    ann = _valid_pos(annual_reference_units)

    if s6 is not None:
        monthly_avg = s6 / 6.0
        daily_avg = monthly_avg / days_in_month
        units = round(daily_avg * billing_days, 2)
        return {
            "units": units,
            "daily_average": round(daily_avg, 4),
            "monthly_average": round(monthly_avg, 2),
            "tier": "Tier 1: 6-Month Average",
        }
    if pm is not None:
        daily_avg = pm / days_in_month
        units = round(daily_avg * billing_days, 2)
        return {
            "units": units,
            "daily_average": round(daily_avg, 4),
            "monthly_average": round(pm, 2),
            "tier": "Tier 2: Previous Month Consumption",
        }
    if ann is not None:
        monthly_avg = ann / 12.0
        daily_avg = monthly_avg / days_in_month
        units = round(daily_avg * billing_days, 2)
        return {
            "units": units,
            "daily_average": round(daily_avg, 4),
            "monthly_average": round(monthly_avg, 2),
            "tier": "Tier 3: 12-Month Divisor Fallback (÷ 12)",
        }

    raise ValueError(
        "Defective meter assessment requires 6-month total, previous month units, "
        "or a 12-month reference reading."
    )


def compute_postpaid_daily_bill(
    *,
    consumer_type: str,
    load_kw: float,
    tariff: Dict[str, Any],
    units: float,
    max_demand_kw: float,
    reading_date: str,
    billing_days: int = 1,
) -> Dict[str, Any]:
    """Calculate daily/period postpaid billing for ST (HT/Demand) and Non-ST (LT) consumers."""
    units = float(units)
    max_demand_kw = float(max_demand_kw)
    if not math.isfinite(units) or units < 0:
        raise ValueError("Units must be a non-negative finite number.")
    if not math.isfinite(max_demand_kw) or max_demand_kw < 0:
        raise ValueError("Max demand must be a non-negative finite number.")

    dt = datetime.strptime(str(reading_date), "%Y-%m-%d")
    days_in_month = calendar.monthrange(dt.year, dt.month)[1]

    gross_ec, slab_breakup = SlabEngine.calculate_energy_charge_with_breakdown(
        units, tariff["slabs"]
    )
    subsidy = min(gross_ec, units * tariff.get("subsidy_rate", 0.0))
    net_ec = max(0.0, gross_ec - subsidy)

    gross_fc = (tariff["fixed_charge"] / days_in_month) * billing_days
    fc_subsidy = gross_fc * tariff.get("fc_subsidy_rate", 0.0)
    net_fc = max(0.0, gross_fc - fc_subsidy)

    demand_charge = 0.0
    billing_demand_kw = max_demand_kw
    if consumer_type.upper() == "ST":
        billing_demand_kw = max(max_demand_kw, 0.75 * float(load_kw))
        demand_charge = (billing_demand_kw * tariff.get("demand_rate", 0.0) / days_in_month) * billing_days
    elif max_demand_kw > float(load_kw):
        excess_kw = max_demand_kw - float(load_kw)
        demand_charge = (excess_kw * tariff.get("demand_rate", 0.0) * 1.5 / days_in_month) * billing_days

    gross_ed = (net_ec + net_fc) * tariff.get("duty_rate", 0.0)
    ed_subsidy = gross_ed * tariff.get("ed_subsidy_rate", 0.0)
    net_ed = max(0.0, gross_ed - ed_subsidy)
    total_bill = round(net_ec + net_fc + demand_charge + net_ed, 2)

    return {
        "units": round(units, 2),
        "gross_ec": round(gross_ec, 2),
        "subsidy": round(subsidy, 2),
        "net_ec": round(net_ec, 2),
        "gross_fc": round(gross_fc, 2),
        "fc_subsidy": round(fc_subsidy, 2),
        "fixed_charge": round(net_fc, 2),
        "demand_charge": round(demand_charge, 2),
        "billing_demand_kw": round(billing_demand_kw, 2),
        "gross_ed": round(gross_ed, 2),
        "ed_subsidy": round(ed_subsidy, 2),
        "duty": round(net_ed, 2),
        "total_amount": total_bill,
        "slab_breakup": slab_breakup,
        "days_in_month": days_in_month,
    }
