"""SolarNet 360: Solar Net Metering Daily Energy Accounting Engine (Layer 1).

Implements daily import/export accounting, MDM validation, immutable energy-credit
ledger updates, reversal/replacement corrections, provisional daily financial
statements, and solar underperformance diagnostics without modifying existing
postpaid/prepaid billing engines.
"""

from __future__ import annotations

import calendar
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from models.solar import (
    SolarConsumer,
    SolarDailyBill,
    SolarDailyEnergyRecord,
    SolarEnergyLedgerEntry,
)


ACTIVE_READING_STATUSES = {"VERIFIED", "ROLLOVER"}
NON_CONSUMPTION_EVENT_STATUSES = {"MISSING", "COMM_FAILURE"}


def normalize_tariff_config(tariff: Any) -> Dict[str, Any]:
    """Normalize either a Tariff model object or a Streamlit category dict."""
    if isinstance(tariff, dict):
        raw_slabs = tariff.get("slabs", [])
        slabs = []
        for s in raw_slabs:
            if "upto" in s:
                upto = s["upto"]
                rate = float(s["rate"])
            else:
                raw_upto = s.get("Upto KWh")
                upto = None if raw_upto is None or float(raw_upto) >= 900000 else float(raw_upto)
                rate = float(s.get("Rate (₹)", 0.0))
            slabs.append({"upto": upto, "rate": rate})
        return {
            "slabs": slabs,
            "fixed_charge": float(tariff.get("fixed_charge", 0.0)),
            "duty_rate": float(tariff.get("duty_rate", 0.0)),
            "subsidy_rate": float(tariff.get("subsidy_rate", 0.0)),
            "demand_rate": float(tariff.get("demand_rate", 0.0)),
            "excess_demand_multiplier": float(tariff.get("excess_demand_multiplier", 1.5)),
            "tod_peak_surcharge": float(tariff.get("tod_peak_surcharge", 0.10)),
            "tod_offpeak_rebate": float(tariff.get("tod_offpeak_rebate", 0.20)),
        }

    raw_slabs = getattr(tariff, "slabs", [])
    slabs = [{"upto": s.get("upto"), "rate": float(s.get("rate", 0.0))} for s in raw_slabs]
    return {
        "slabs": slabs,
        "fixed_charge": float(getattr(tariff, "fixed_charge", 0.0)),
        "duty_rate": float(getattr(tariff, "duty_rate", 0.0)),
        "subsidy_rate": float(getattr(tariff, "subsidy_rate", 0.0)),
        "demand_rate": float(getattr(tariff, "demand_rate", 0.0)),
        "excess_demand_multiplier": float(getattr(tariff, "excess_demand_multiplier", 1.5)),
        "tod_peak_surcharge": float(getattr(tariff, "tod_peak_surcharge", 0.10)),
        "tod_offpeak_rebate": float(getattr(tariff, "tod_offpeak_rebate", 0.20)),
    }


def calculate_solar_slab_charge(
    units: float, slabs: List[Dict[str, Any]]
) -> Tuple[float, List[Dict[str, Any]]]:
    """Calculate telescopic slab energy charges using cumulative `upto` ceilings."""
    units = float(units)
    if not math.isfinite(units) or units < 0:
        raise ValueError("Billable units must be a non-negative finite number.")
    if not slabs:
        raise ValueError("At least one tariff slab is required.")

    sorted_slabs = sorted(
        slabs,
        key=lambda s: float("inf") if s["upto"] is None else float(s["upto"]),
    )

    remaining = units
    prev_limit = 0.0
    total_charge = 0.0
    breakup: List[Dict[str, Any]] = []

    for slab in sorted_slabs:
        if remaining <= 0:
            break
        limit = slab["upto"]
        rate = float(slab["rate"])
        if rate < 0 or not math.isfinite(rate):
            raise ValueError("Tariff slab rate must be a non-negative finite number.")

        slab_start = prev_limit
        if limit is None:
            slab_units = remaining
            slab_label = f"{int(slab_start) + 1}-Above"
        else:
            limit_val = float(limit)
            if limit_val <= prev_limit:
                raise ValueError("Tariff slab upper limits must strictly increase.")
            slab_size = limit_val - prev_limit
            slab_units = min(remaining, slab_size)
            slab_label = f"{int(slab_start) + 1}-{limit_val:g}"
            prev_limit = limit_val

        amount = round(slab_units * rate, 4)
        total_charge += amount
        breakup.append(
            {
                "slab": slab_label,
                "units": round(slab_units, 4),
                "rate": rate,
                "amount": round(amount, 2),
            }
        )
        remaining -= slab_units

    return round(total_charge, 4), breakup


class SolarPerformanceAnalyzer:
    """Detects abnormal solar export drops while distinguishing meter/comm/load causes."""

    @staticmethod
    def evaluate(
        reading_status: str,
        daily_import: Optional[float],
        daily_export: Optional[float],
        historical_records: List[SolarDailyEnergyRecord],
        solar_generation_kwh: Optional[float] = None,
        min_baseline_days: int = 3,
        drop_ratio_threshold: float = 0.40,
    ) -> Dict[str, Any]:
        if reading_status in NON_CONSUMPTION_EVENT_STATUSES:
            return {
                "status": "COMM_OR_METER_ISSUE",
                "severity": "WARNING",
                "message": (
                    f"Meter reading status is {reading_status}; low/absent export cannot be "
                    "attributed to solar plant performance until MDM communication recovers."
                ),
            }
        if reading_status not in ACTIVE_READING_STATUSES or daily_export is None or daily_import is None:
            return {
                "status": "UNVERIFIED_READING",
                "severity": "WARNING",
                "message": f"Reading status {reading_status} requires MDM verification before analytics.",
            }

        verified_exports = [
            r.export_kwh
            for r in historical_records
            if r.reading_status in ACTIVE_READING_STATUSES and r.export_kwh is not None
        ]
        verified_imports = [
            r.import_kwh
            for r in historical_records
            if r.reading_status in ACTIVE_READING_STATUSES and r.import_kwh is not None
        ]

        if len(verified_exports) < min_baseline_days:
            return {
                "status": "INSUFFICIENT_HISTORY",
                "severity": "INFO",
                "message": f"Need at least {min_baseline_days} verified prior days for export baseline.",
            }

        baseline_export = sum(verified_exports[-14:]) / len(verified_exports[-14:])
        baseline_import = sum(verified_imports[-14:]) / len(verified_imports[-14:])

        if baseline_export < 2.0:
            return {
                "status": "NORMAL",
                "severity": "INFO",
                "baseline_export_kwh": round(baseline_export, 2),
                "message": "Baseline export is too small to flag an underperformance drop.",
            }

        ratio = daily_export / baseline_export
        if ratio >= drop_ratio_threshold:
            return {
                "status": "NORMAL",
                "severity": "INFO",
                "baseline_export_kwh": round(baseline_export, 2),
                "observed_export_kwh": round(daily_export, 2),
                "message": "Daily solar export is within expected baseline range.",
            }

        # Distinguish reduced generation vs increased self-consumption
        if solar_generation_kwh is not None and solar_generation_kwh >= 0.7 * baseline_export:
            cause = "INCREASED_SELF_CONSUMPTION"
            msg = (
                f"Export dropped to {daily_export:.2f} kWh vs {baseline_export:.2f} kWh baseline, "
                f"but solar generation ({solar_generation_kwh:.2f} kWh) is healthy — likely higher daytime self-consumption."
            )
        elif daily_import > baseline_import * 1.35:
            cause = "SELF_CONSUMPTION_OR_WEATHER_VARIATION"
            msg = (
                f"Export dropped to {daily_export:.2f} kWh (baseline {baseline_export:.2f} kWh) while "
                f"grid import rose to {daily_import:.2f} kWh (baseline {baseline_import:.2f} kWh) — "
                "could reflect cloudy weather or increased daytime load; verify generation meter before raising plant fault."
            )
        else:
            cause = "POTENTIAL_PLANT_UNDERPERFORMANCE"
            msg = (
                f"Abnormal export drop: {daily_export:.2f} kWh vs {baseline_export:.2f} kWh rolling baseline "
                "without corresponding import surge. Inspect inverter/generation meter and shading."
            )

        return {
            "status": cause,
            "severity": "ALERT" if cause == "POTENTIAL_PLANT_UNDERPERFORMANCE" else "WARNING",
            "baseline_export_kwh": round(baseline_export, 2),
            "observed_export_kwh": round(daily_export, 2),
            "export_ratio": round(ratio, 2),
            "message": msg,
        }


class SolarDailyAccountingEngine:
    """Core daily accounting processor for SolarNet 360."""

    def __init__(self) -> None:
        self.energy_records: List[SolarDailyEnergyRecord] = []
        self.ledger_entries: List[SolarEnergyLedgerEntry] = []
        self.daily_bills: List[SolarDailyBill] = []

    @staticmethod
    def _new_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"

    @staticmethod
    def _validate_finite_non_negative(name: str, value: float) -> float:
        val = float(value)
        if not math.isfinite(val) or val < 0:
            raise ValueError(f"{name} must be a non-negative finite number.")
        return val

    @staticmethod
    def _parse_date(reading_date: str) -> datetime:
        try:
            return datetime.strptime(str(reading_date), "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("reading_date must be in YYYY-MM-DD format.") from exc

    def _has_active_reading(self, consumer_id: str, reading_date: str) -> bool:
        return any(
            r.consumer_id == consumer_id
            and r.reading_date == reading_date
            and r.reading_status in ACTIVE_READING_STATUSES
            for r in self.energy_records
        )

    def _resolve_cumulative_delta(
        self,
        consumer: SolarConsumer,
        import_cumulative: float,
        export_cumulative: float,
        prev_import_cumulative: Optional[float],
        prev_export_cumulative: Optional[float],
    ) -> Tuple[Optional[float], Optional[float], str, List[str]]:
        prev_imp = (
            prev_import_cumulative
            if prev_import_cumulative is not None
            else consumer.last_import_cumulative_kwh
        )
        prev_exp = (
            prev_export_cumulative
            if prev_export_cumulative is not None
            else consumer.last_export_cumulative_kwh
        )

        if prev_imp is None or prev_exp is None:
            raise ValueError(
                "Previous cumulative import/export readings are required for CUMULATIVE_DELTA calculation."
            )

        prev_imp = self._validate_finite_non_negative("Previous import cumulative", prev_imp)
        prev_exp = self._validate_finite_non_negative("Previous export cumulative", prev_exp)
        import_cumulative = self._validate_finite_non_negative("Import cumulative", import_cumulative)
        export_cumulative = self._validate_finite_non_negative("Export cumulative", export_cumulative)

        notes: List[str] = []
        status = "VERIFIED"
        reg_max = consumer.meter_register_max_kwh

        def _delta(curr: float, prev: float, label: str) -> Optional[float]:
            nonlocal status
            if curr >= prev:
                return round(curr - prev, 4)
            if reg_max and reg_max > 0 and prev >= 0.8 * reg_max and curr <= 0.2 * reg_max:
                status = "ROLLOVER"
                notes.append(f"{label} register rollover detected across max {reg_max}.")
                return round((reg_max - prev) + curr, 4)
            status = "RESET_DETECTED"
            notes.append(
                f"{label} register decreased ({curr} < {prev}) without valid rollover."
            )
            return None

        daily_imp = _delta(import_cumulative, prev_imp, "Import")
        daily_exp = _delta(export_cumulative, prev_exp, "Export")
        if status == "RESET_DETECTED" or daily_imp is None or daily_exp is None:
            return None, None, "RESET_DETECTED", notes
        return daily_imp, daily_exp, status, notes

    def process_daily_reading(
        self,
        consumer: SolarConsumer,
        tariff: Any,
        reading_date: str,
        *,
        source_type: str = "INTERVAL",
        daily_import_kwh: Optional[float] = None,
        daily_export_kwh: Optional[float] = None,
        import_cumulative_kwh: Optional[float] = None,
        export_cumulative_kwh: Optional[float] = None,
        prev_import_cumulative_kwh: Optional[float] = None,
        prev_export_cumulative_kwh: Optional[float] = None,
        meter_status: str = "OK",
        tod_import: Optional[Dict[str, float]] = None,
        tod_export: Optional[Dict[str, float]] = None,
        max_demand_kw: float = 0.0,
        solar_generation_kwh: Optional[float] = None,
        max_daily_import_kwh: Optional[float] = None,
        max_daily_export_kwh: Optional[float] = None,
        allow_duplicate: bool = False,
        replaces_record_id: Optional[str] = None,
        transaction_status: str = "POSTED",
    ) -> Dict[str, Any]:
        """Process one day's smart meter data for a solar net-metering consumer."""
        if not consumer.solar_connection_flag:
            raise ValueError(f"Consumer {consumer.consumer_id} is not flagged as a solar net-meter connection.")
        if consumer.status != "ACTIVE":
            raise ValueError(f"Consumer {consumer.consumer_id} is not ACTIVE (status={consumer.status}).")

        dt = self._parse_date(reading_date)
        reading_month = dt.strftime("%Y-%m")
        if reading_month < consumer.billing_cycle:
            raise ValueError(
                f"Cannot post reading to {reading_month}; active billing cycle is {consumer.billing_cycle}."
            )

        if not allow_duplicate and self._has_active_reading(consumer.consumer_id, reading_date):
            raise ValueError(
                f"Duplicate reading for consumer {consumer.consumer_id} on {reading_date}. "
                "Use correct_daily_reading() for reversal and replacement."
            )

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        meter_status_norm = meter_status.strip().upper()

        # 1. Missing or communication failure: NEVER treat as zero consumption.
        if meter_status_norm in NON_CONSUMPTION_EVENT_STATUSES:
            record = SolarDailyEnergyRecord(
                record_id=self._new_id("SDE"),
                consumer_id=consumer.consumer_id,
                meter_number=consumer.meter_number,
                reading_date=reading_date,
                import_kwh=None,
                export_kwh=None,
                net_energy_kwh=None,
                reading_status=meter_status_norm,
                source_type="MDM_EVENT",
                created_date=now_iso,
                validation_notes=[
                    f"MDM status {meter_status_norm}: missing reading is never interpreted as zero consumption."
                ],
                replaces_record_id=replaces_record_id,
            )
            self.energy_records.append(record)
            perf = SolarPerformanceAnalyzer.evaluate(
                meter_status_norm, None, None, self.energy_records, solar_generation_kwh
            )
            return {
                "status": "NO_POSTING_MISSING_DATA",
                "energy_record": record.as_dict(),
                "ledger_entry": None,
                "daily_bill": None,
                "underperformance_alert": perf,
                "consumer_state": consumer.as_dict(),
            }

        # 2. Compute daily import and export depending on MDM source type
        source_norm = source_type.strip().upper()
        validation_notes: List[str] = []
        if source_norm == "CUMULATIVE_DELTA":
            if import_cumulative_kwh is None or export_cumulative_kwh is None:
                raise ValueError("import_cumulative_kwh and export_cumulative_kwh are required for CUMULATIVE_DELTA.")
            imp_kwh, exp_kwh, reading_status, delta_notes = self._resolve_cumulative_delta(
                consumer,
                import_cumulative_kwh,
                export_cumulative_kwh,
                prev_import_cumulative_kwh,
                prev_export_cumulative_kwh,
            )
            validation_notes.extend(delta_notes)
            if reading_status == "RESET_DETECTED" or imp_kwh is None or exp_kwh is None:
                record = SolarDailyEnergyRecord(
                    record_id=self._new_id("SDE"),
                    consumer_id=consumer.consumer_id,
                    meter_number=consumer.meter_number,
                    reading_date=reading_date,
                    import_kwh=None,
                    export_kwh=None,
                    net_energy_kwh=None,
                    reading_status="RESET_DETECTED",
                    source_type=source_norm,
                    created_date=now_iso,
                    import_cumulative_kwh=float(import_cumulative_kwh),
                    export_cumulative_kwh=float(export_cumulative_kwh),
                    validation_notes=validation_notes,
                    replaces_record_id=replaces_record_id,
                )
                self.energy_records.append(record)
                return {
                    "status": "VALIDATION_FAILED",
                    "reason": "; ".join(validation_notes),
                    "energy_record": record.as_dict(),
                    "ledger_entry": None,
                    "daily_bill": None,
                    "consumer_state": consumer.as_dict(),
                }
        elif source_norm in ("INTERVAL", "CORRECTION"):
            if daily_import_kwh is None or daily_export_kwh is None:
                raise ValueError("daily_import_kwh and daily_export_kwh are required.")
            imp_kwh = self._validate_finite_non_negative("Daily import kWh", daily_import_kwh)
            exp_kwh = self._validate_finite_non_negative("Daily export kWh", daily_export_kwh)
            reading_status = "VERIFIED"
        else:
            raise ValueError(f"Unsupported source_type '{source_type}'.")

        # 3. Abnormal delta protection
        imp_cap = max_daily_import_kwh if max_daily_import_kwh is not None else max(100.0, consumer.sanctioned_load_kw * 24.0 * 1.5)
        exp_cap = max_daily_export_kwh if max_daily_export_kwh is not None else max(100.0, consumer.solar_capacity_kw * 24.0)
        net_kwh = round(imp_kwh - exp_kwh, 4)

        if imp_kwh > imp_cap or exp_kwh > exp_cap:
            validation_notes.append(
                f"Abnormal delta detected (import={imp_kwh} cap={imp_cap}, export={exp_kwh} cap={exp_cap})."
            )
            record = SolarDailyEnergyRecord(
                record_id=self._new_id("SDE"),
                consumer_id=consumer.consumer_id,
                meter_number=consumer.meter_number,
                reading_date=reading_date,
                import_kwh=imp_kwh,
                export_kwh=exp_kwh,
                net_energy_kwh=net_kwh,
                reading_status="ABNORMAL_DELTA",
                source_type=source_norm,
                created_date=now_iso,
                import_cumulative_kwh=import_cumulative_kwh,
                export_cumulative_kwh=export_cumulative_kwh,
                validation_notes=validation_notes,
                replaces_record_id=replaces_record_id,
            )
            self.energy_records.append(record)
            return {
                "status": "VALIDATION_FAILED",
                "reason": validation_notes[-1],
                "energy_record": record.as_dict(),
                "ledger_entry": None,
                "daily_bill": None,
                "consumer_state": consumer.as_dict(),
            }

        # 4. Underperformance analytics (evaluated against prior verified history before appending today's record)
        prior_records = [r for r in self.energy_records if r.consumer_id == consumer.consumer_id]
        perf_alert = SolarPerformanceAnalyzer.evaluate(
            reading_status, imp_kwh, exp_kwh, prior_records, solar_generation_kwh
        )

        # 5. Record verified energy entry
        record = SolarDailyEnergyRecord(
            record_id=self._new_id("SDE"),
            consumer_id=consumer.consumer_id,
            meter_number=consumer.meter_number,
            reading_date=reading_date,
            import_kwh=round(imp_kwh, 4),
            export_kwh=round(exp_kwh, 4),
            net_energy_kwh=net_kwh,
            reading_status=reading_status,
            source_type=source_norm,
            created_date=now_iso,
            import_cumulative_kwh=import_cumulative_kwh,
            export_cumulative_kwh=export_cumulative_kwh,
            tod_import=tod_import,
            tod_export=tod_export,
            validation_notes=validation_notes,
            replaces_record_id=replaces_record_id,
        )
        self.energy_records.append(record)

        # 6. Running Energy Credit Ledger logic:
        #    - Net export (net_kwh < 0) increases energy credit balance.
        #    - Net import (net_kwh > 0) draws down energy credit first; remainder is billable import.
        opening_credit = round(float(consumer.energy_credit_balance_kwh), 4)
        if net_kwh < 0:
            credit_adjustment = round(abs(net_kwh), 4)
            closing_credit = round(opening_credit + credit_adjustment, 4)
            billable_import_kwh = 0.0
        elif net_kwh > 0:
            credit_used = min(opening_credit, net_kwh)
            credit_adjustment = round(-credit_used, 4)
            closing_credit = round(opening_credit - credit_used, 4)
            billable_import_kwh = round(net_kwh - credit_used, 4)
        else:
            credit_adjustment = 0.0
            closing_credit = opening_credit
            billable_import_kwh = 0.0

        consumer.energy_credit_balance_kwh = closing_credit
        if import_cumulative_kwh is not None:
            consumer.last_import_cumulative_kwh = float(import_cumulative_kwh)
        if export_cumulative_kwh is not None:
            consumer.last_export_cumulative_kwh = float(export_cumulative_kwh)
        consumer.last_reading_date = reading_date

        ledger_entry = SolarEnergyLedgerEntry(
            transaction_id=self._new_id("SEL"),
            consumer_id=consumer.consumer_id,
            transaction_date=reading_date,
            opening_credit=opening_credit,
            import_kwh=round(imp_kwh, 4),
            export_kwh=round(exp_kwh, 4),
            credit_adjustment=credit_adjustment,
            billable_import_kwh=billable_import_kwh,
            closing_credit=closing_credit,
            billing_period=reading_month,
            transaction_status=transaction_status,
            source_reading_id=record.record_id,
            notes="Surplus injected into energy credit"
            if credit_adjustment > 0
            else "Credit applied to grid import"
            if credit_adjustment < 0
            else "Zero net energy day",
        )
        self.ledger_entries.append(ledger_entry)

        # 7. Provisional Daily Financial Statement (Layer 1)
        t_cfg = normalize_tariff_config(tariff)
        days_in_month = calendar.monthrange(dt.year, dt.month)[1]
        provisional_energy, slab_breakup = calculate_solar_slab_charge(
            billable_import_kwh, t_cfg["slabs"]
        )
        provisional_subsidy = min(
            provisional_energy, round(billable_import_kwh * t_cfg["subsidy_rate"], 4)
        )
        net_prov_energy = max(0.0, provisional_energy - provisional_subsidy)

        # Optional ToD matching adjustment on billable import when ToD registers exist
        tod_adj = 0.0
        if tod_import is not None and tod_export is not None and billable_import_kwh > 0:
            base_rate = min(s["rate"] for s in t_cfg["slabs"])
            peak_net = max(0.0, float(tod_import.get("peak", 0.0)) - float(tod_export.get("peak", 0.0)))
            offpeak_net = max(0.0, float(tod_import.get("offpeak", 0.0)) - float(tod_export.get("offpeak", 0.0)))
            tod_adj = round(
                (peak_net * base_rate * t_cfg["tod_peak_surcharge"])
                - (offpeak_net * base_rate * t_cfg["tod_offpeak_rebate"]),
                2,
            )

        # Fixed, demand, and duty are kept clearly separated as regulatory memos
        fixed_memo = round(t_cfg["fixed_charge"] / days_in_month, 2)
        demand_memo = 0.0
        if max_demand_kw > consumer.sanctioned_load_kw:
            excess_kw = max_demand_kw - consumer.sanctioned_load_kw
            demand_memo = round(
                excess_kw * t_cfg["demand_rate"] * t_cfg["excess_demand_multiplier"] / days_in_month,
                2,
            )
        duty_memo = round((net_prov_energy + fixed_memo) * t_cfg["duty_rate"], 2)
        payable_energy_only = round(max(0.0, net_prov_energy + tod_adj), 2)
        total_estimated = round(payable_energy_only + fixed_memo + demand_memo + duty_memo, 2)

        daily_bill = SolarDailyBill(
            bill_id=self._new_id("SDB"),
            consumer_id=consumer.consumer_id,
            reading_date=reading_date,
            billing_period=reading_month,
            reading_status=reading_status,
            import_kwh=round(imp_kwh, 4),
            export_kwh=round(exp_kwh, 4),
            daily_net_kwh=net_kwh,
            opening_credit_kwh=opening_credit,
            closing_credit_kwh=closing_credit,
            billable_import_kwh=billable_import_kwh,
            provisional_energy_charge=round(provisional_energy, 2),
            provisional_subsidy=round(provisional_subsidy, 2),
            provisional_tod_adjustment=tod_adj,
            provisional_fixed_charge_memo=fixed_memo,
            provisional_demand_charge_memo=demand_memo,
            provisional_duty_memo=duty_memo,
            provisional_payable_energy_only=payable_energy_only,
            provisional_total_estimated=total_estimated,
            slab_breakup=slab_breakup,
            underperformance_alert=perf_alert,
        )
        self.daily_bills.append(daily_bill)

        return {
            "status": "POSTED",
            "energy_record": record.as_dict(),
            "ledger_entry": ledger_entry.as_dict(),
            "daily_bill": daily_bill.as_dict(),
            "underperformance_alert": perf_alert,
            "consumer_state": consumer.as_dict(),
        }

    def correct_daily_reading(
        self,
        consumer: SolarConsumer,
        tariff: Any,
        reading_date: str,
        *,
        corrected_import_kwh: float,
        corrected_export_kwh: float,
        reason: str = "MDM reading correction",
        tod_import: Optional[Dict[str, float]] = None,
        tod_export: Optional[Dict[str, float]] = None,
        max_demand_kw: float = 0.0,
    ) -> Dict[str, Any]:
        """Correct a previously posted reading using immutable reversal + replacement transactions."""
        old_record = next(
            (
                r
                for r in reversed(self.energy_records)
                if r.consumer_id == consumer.consumer_id
                and r.reading_date == reading_date
                and r.reading_status in ACTIVE_READING_STATUSES
            ),
            None,
        )
        if old_record is None:
            raise ValueError(
                f"No active verified reading found for {consumer.consumer_id} on {reading_date} to reverse."
            )

        old_ledger = next(
            (
                e
                for e in reversed(self.ledger_entries)
                if e.source_reading_id == old_record.record_id
            ),
            None,
        )
        if old_ledger is None:
            raise ValueError(f"Ledger entry for reading {old_record.record_id} not found.")

        # Mark historical energy record reversed without deleting it
        old_record.reading_status = "REVERSED"
        old_record.validation_notes.append(f"Reversed: {reason}")

        # Post immutable reversal ledger transaction
        opening_credit = round(float(consumer.energy_credit_balance_kwh), 4)
        reversal_adj = round(-old_ledger.credit_adjustment, 4)
        closing_credit = round(max(0.0, opening_credit + reversal_adj), 4)
        consumer.energy_credit_balance_kwh = closing_credit

        reversal_entry = SolarEnergyLedgerEntry(
            transaction_id=self._new_id("SEL"),
            consumer_id=consumer.consumer_id,
            transaction_date=reading_date,
            opening_credit=opening_credit,
            import_kwh=old_ledger.import_kwh,
            export_kwh=old_ledger.export_kwh,
            credit_adjustment=reversal_adj,
            billable_import_kwh=-old_ledger.billable_import_kwh,
            closing_credit=closing_credit,
            billing_period=old_ledger.billing_period,
            transaction_status="REVERSAL",
            source_reading_id=old_record.record_id,
            notes=f"Reversal of {old_record.record_id}: {reason}",
        )
        self.ledger_entries.append(reversal_entry)

        # Post replacement reading and ledger entry
        replacement_result = self.process_daily_reading(
            consumer=consumer,
            tariff=tariff,
            reading_date=reading_date,
            source_type="CORRECTION",
            daily_import_kwh=corrected_import_kwh,
            daily_export_kwh=corrected_export_kwh,
            tod_import=tod_import,
            tod_export=tod_export,
            max_demand_kw=max_demand_kw,
            allow_duplicate=True,
            replaces_record_id=old_record.record_id,
            transaction_status="REPLACEMENT",
        )
        return {
            "status": "CORRECTED",
            "reversed_record_id": old_record.record_id,
            "reversal_ledger_entry": reversal_entry.as_dict(),
            "replacement": replacement_result,
        }
