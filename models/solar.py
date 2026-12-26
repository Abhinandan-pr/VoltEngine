"""Data models for SolarNet 360 net-metering daily energy accounting & billing."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class SolarConsumer:
    """SOLAR_CONSUMER_M: Master record for a rooftop solar net-metering consumer."""

    consumer_id: str
    meter_number: str
    solar_connection_flag: bool = True
    tariff_category: str = "RES-101"
    solar_commissioning_date: str = "2026-01-01"
    billing_cycle: str = "2026-12"
    sanctioned_load_kw: float = 5.0
    solar_capacity_kw: float = 5.0
    last_import_cumulative_kwh: Optional[float] = None
    last_export_cumulative_kwh: Optional[float] = None
    last_reading_date: Optional[str] = None
    energy_credit_balance_kwh: float = 0.0
    meter_register_max_kwh: Optional[float] = None
    status: str = "ACTIVE"
    name: str = ""
    address: str = ""
    tod_credit_balances: Dict[str, float] = field(
        default_factory=lambda: {"normal": 0.0, "offpeak": 0.0, "peak": 0.0}
    )

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SolarDailyEnergyRecord:
    """SOLAR_DAILY_ENERGY_T: Daily import/export meter reading & validation record."""

    record_id: str
    consumer_id: str
    meter_number: str
    reading_date: str
    import_kwh: Optional[float]
    export_kwh: Optional[float]
    net_energy_kwh: Optional[float]
    reading_status: str
    source_type: str
    created_date: str
    import_cumulative_kwh: Optional[float] = None
    export_cumulative_kwh: Optional[float] = None
    tod_import: Optional[Dict[str, float]] = None
    tod_export: Optional[Dict[str, float]] = None
    validation_notes: List[str] = field(default_factory=list)
    replaces_record_id: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SolarEnergyLedgerEntry:
    """SOLAR_ENERGY_LEDGER_T: Immutable energy-credit/debit ledger transaction."""

    transaction_id: str
    consumer_id: str
    transaction_date: str
    opening_credit: float
    import_kwh: float
    export_kwh: float
    credit_adjustment: float
    billable_import_kwh: float
    closing_credit: float
    billing_period: str
    transaction_status: str
    source_reading_id: str
    notes: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SolarDailyBill:
    """SOLAR_DAILY_BILL_T: Daily provisional financial statement (Layer 1)."""

    bill_id: str
    consumer_id: str
    reading_date: str
    billing_period: str
    reading_status: str
    import_kwh: float
    export_kwh: float
    daily_net_kwh: float
    opening_credit_kwh: float
    closing_credit_kwh: float
    billable_import_kwh: float
    provisional_energy_charge: float
    provisional_subsidy: float
    provisional_tod_adjustment: float
    provisional_fixed_charge_memo: float
    provisional_demand_charge_memo: float
    provisional_duty_memo: float
    provisional_payable_energy_only: float
    provisional_total_estimated: float
    slab_breakup: List[Dict[str, Any]] = field(default_factory=list)
    is_provisional: bool = True
    settlement_note: str = (
        "Provisional daily energy accounting statement. Final charges, carry-forward "
        "credits, fixed/demand charges, and duties are governed by monthly regulatory settlement."
    )
    underperformance_alert: Optional[Dict[str, Any]] = None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SolarMonthlySettlement:
    """Layer 2: Monthly regulatory net-metering settlement & reconciliation."""

    consumer_id: str
    billing_period: str
    total_import_kwh: float
    total_export_kwh: float
    opening_carry_forward_credit_kwh: float
    gross_available_credit_kwh: float
    net_billed_units_kwh: float
    closing_carry_forward_credit_kwh: float
    verified_reading_days: int
    missing_reading_dates: List[str]
    anomaly_reading_dates: List[str]
    gross_energy_charge: float
    subsidy: float
    net_energy_charge: float
    fixed_charge: float
    demand_charge: float
    electricity_duty: float
    total_regulatory_bill: float
    provisional_daily_energy_total: float
    provisional_daily_estimated_total: float
    reconciliation_variance: float
    slab_breakup: List[Dict[str, Any]] = field(default_factory=list)
    next_billing_period: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)
