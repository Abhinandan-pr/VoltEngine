"""Django ORM persistence models for VoltEngine Prepaid RMS & SolarNet 360."""

from __future__ import annotations

from django.db import models


class TariffCategory(models.Model):
    cat_id = models.CharField(max_length=32, unique=True)
    name = models.CharField(max_length=120)
    fixed_charge = models.FloatField(default=140.0)
    fc_subsidy_rate = models.FloatField(default=0.0)
    demand_rate = models.FloatField(default=220.0)
    subsidy_rate = models.FloatField(default=0.0)
    duty_rate = models.FloatField(default=0.06)
    ed_subsidy_rate = models.FloatField(default=0.0)
    tod_peak_surcharge = models.FloatField(default=0.15)
    tod_offpeak_rebate = models.FloatField(default=0.20)
    slabs = models.JSONField(default=list)

    class Meta:
        ordering = ["cat_id"]
        verbose_name_plural = "Tariff Categories"

    def as_dict(self) -> dict:
        return {
            "cat_id": self.cat_id,
            "name": self.name,
            "fixed_charge": self.fixed_charge,
            "fc_subsidy_rate": self.fc_subsidy_rate,
            "demand_rate": self.demand_rate,
            "subsidy_rate": self.subsidy_rate,
            "duty_rate": self.duty_rate,
            "ed_subsidy_rate": self.ed_subsidy_rate,
            "tod_peak_surcharge": self.tod_peak_surcharge,
            "tod_offpeak_rebate": self.tod_offpeak_rebate,
            "slabs": self.slabs,
        }

    def __str__(self) -> str:
        return f"{self.cat_id} ({self.name})"


class PrepaidConsumerRecord(models.Model):
    consumer_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=120, default="Consumer")
    address = models.CharField(max_length=255, default="Sector 4, Zone North")
    category_id = models.CharField(max_length=32, default="RES-101")
    wallet_balance = models.FloatField(default=0.0)
    arrear_balance = models.FloatField(default=0.0)
    load_kw = models.FloatField(default=2.0)
    installment_daily = models.FloatField(default=0.0)
    installment_recovery_days = models.IntegerField(default=0)
    last_reading = models.FloatField(default=0.0)
    current_billing_month = models.CharField(max_length=7)
    status = models.CharField(max_length=24, default="ACTIVE")
    negative_days = models.IntegerField(default=0)
    amendments = models.JSONField(default=list)
    conversion_details = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def installment(self) -> dict:
        return {
            "daily": self.installment_daily,
            "recovery_days": self.installment_recovery_days,
        }

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.consumer_id} ({self.category_id})"


class PrepaidReadingLog(models.Model):
    consumer = models.ForeignKey(
        PrepaidConsumerRecord, on_delete=models.CASCADE, related_name="readings"
    )
    reading_date = models.CharField(max_length=10)
    previous_reading = models.FloatField(default=0.0)
    current_reading = models.FloatField(default=0.0)
    reading_status = models.CharField(max_length=24, default="OK")
    units_normal = models.FloatField(default=0.0)
    units_offpeak = models.FloatField(default=0.0)
    units_peak = models.FloatField(default=0.0)
    total_units = models.FloatField(default=0.0)
    ec_calculation = models.CharField(max_length=255, default="")
    base_ec = models.FloatField(default=0.0)
    ec_subsidy = models.FloatField(default=0.0)
    tod_adj = models.FloatField(default=0.0)
    net_ec = models.FloatField(default=0.0)
    gross_ed = models.FloatField(default=0.0)
    ed_subsidy = models.FloatField(default=0.0)
    duty = models.FloatField(default=0.0)
    gross_fc = models.FloatField(default=0.0)
    fc_subsidy = models.FloatField(default=0.0)
    fc = models.FloatField(default=0.0)
    excess_md = models.FloatField(default=0.0)
    inst = models.FloatField(default=0.0)
    recharge_amount = models.FloatField(default=0.0)
    recharge_cancellation = models.FloatField(default=0.0)
    credit_debit_adj = models.FloatField(default=0.0)
    virtual_vc_adj = models.FloatField(default=0.0)
    current_assessment = models.FloatField(default=0.0)
    total_deducted = models.FloatField(default=0.0)
    wallet_after = models.FloatField(default=0.0)
    remarks = models.CharField(max_length=255, default="-")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["reading_date", "id"]

    def as_log_dict(self) -> dict:
        return {
            "Date": self.reading_date,
            "Consumer ID": self.consumer.consumer_id,
            "Prev Reading": self.previous_reading,
            "Curr Reading": self.current_reading,
            "Reading Status": self.reading_status,
            "Norm (U)": self.units_normal,
            "Off-Pk (U)": self.units_offpeak,
            "Peak (U)": self.units_peak,
            "Total Units": self.total_units,
            "EC Calculation": self.ec_calculation,
            "Base EC": self.base_ec,
            "EC Subsidy": self.ec_subsidy,
            "ToD Adj": self.tod_adj,
            "Net EC": self.net_ec,
            "Gross ED": self.gross_ed,
            "ED Subsidy": self.ed_subsidy,
            "Duty": self.duty,
            "Gross FC": self.gross_fc,
            "FC Subsidy": self.fc_subsidy,
            "FC": self.fc,
            "Excess MD": self.excess_md,
            "Inst": self.inst,
            "Recharge": self.recharge_amount,
            "Recharge Cancel": self.recharge_cancellation,
            "Cr/Dr Adj": self.credit_debit_adj,
            "Virtual VC": self.virtual_vc_adj,
            "Current Assessment": self.current_assessment,
            "Total Deducted": self.total_deducted,
            "Wallet": self.wallet_after,
            "Remarks": self.remarks,
        }


class PrepaidLedgerEntry(models.Model):
    consumer = models.ForeignKey(
        PrepaidConsumerRecord, on_delete=models.CASCADE, related_name="ledger_entries"
    )
    entry_date = models.CharField(max_length=10)
    description = models.CharField(max_length=255)
    amount = models.FloatField(default=0.0)
    entry_type = models.CharField(max_length=24)
    running_balance = models.FloatField(default=0.0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class PrepaidSettlementRecord(models.Model):
    consumer = models.ForeignKey(
        PrepaidConsumerRecord, on_delete=models.CASCADE, related_name="settlements"
    )
    month = models.CharField(max_length=7)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("consumer", "month")
        ordering = ["-month"]


class SolarConsumerRecord(models.Model):
    """SOLAR_CONSUMER_M persistence table."""

    consumer_id = models.CharField(max_length=64, unique=True)
    meter_number = models.CharField(max_length=64)
    solar_connection_flag = models.BooleanField(default=True)
    tariff_category = models.CharField(max_length=32, default="RES-101")
    solar_commissioning_date = models.CharField(max_length=10, default="2026-01-01")
    billing_cycle = models.CharField(max_length=7, default="2026-12")
    sanctioned_load_kw = models.FloatField(default=5.0)
    solar_capacity_kw = models.FloatField(default=5.0)
    last_import_cumulative_kwh = models.FloatField(null=True, blank=True)
    last_export_cumulative_kwh = models.FloatField(null=True, blank=True)
    last_reading_date = models.CharField(max_length=10, null=True, blank=True)
    energy_credit_balance_kwh = models.FloatField(default=0.0)
    meter_register_max_kwh = models.FloatField(null=True, blank=True)
    status = models.CharField(max_length=24, default="ACTIVE")
    name = models.CharField(max_length=120, blank=True, default="")
    address = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.consumer_id} ({self.meter_number})"


class SolarDailyEnergyRecordModel(models.Model):
    """SOLAR_DAILY_ENERGY_T persistence table."""

    record_id = models.CharField(max_length=64, unique=True)
    consumer = models.ForeignKey(
        SolarConsumerRecord, on_delete=models.CASCADE, related_name="energy_records"
    )
    meter_number = models.CharField(max_length=64)
    reading_date = models.CharField(max_length=10)
    import_kwh = models.FloatField(null=True, blank=True)
    export_kwh = models.FloatField(null=True, blank=True)
    net_energy_kwh = models.FloatField(null=True, blank=True)
    reading_status = models.CharField(max_length=32)
    source_type = models.CharField(max_length=32)
    created_date = models.CharField(max_length=40)
    import_cumulative_kwh = models.FloatField(null=True, blank=True)
    export_cumulative_kwh = models.FloatField(null=True, blank=True)
    tod_import = models.JSONField(null=True, blank=True)
    tod_export = models.JSONField(null=True, blank=True)
    validation_notes = models.JSONField(default=list)
    replaces_record_id = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        ordering = ["reading_date", "id"]


class SolarEnergyLedgerModel(models.Model):
    """SOLAR_ENERGY_LEDGER_T persistence table."""

    transaction_id = models.CharField(max_length=64, unique=True)
    consumer = models.ForeignKey(
        SolarConsumerRecord, on_delete=models.CASCADE, related_name="ledger_entries"
    )
    transaction_date = models.CharField(max_length=10)
    opening_credit = models.FloatField(default=0.0)
    import_kwh = models.FloatField(default=0.0)
    export_kwh = models.FloatField(default=0.0)
    credit_adjustment = models.FloatField(default=0.0)
    billable_import_kwh = models.FloatField(default=0.0)
    closing_credit = models.FloatField(default=0.0)
    billing_period = models.CharField(max_length=7)
    transaction_status = models.CharField(max_length=24)
    source_reading_id = models.CharField(max_length=64)
    notes = models.CharField(max_length=255, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class SolarDailyBillModel(models.Model):
    """SOLAR_DAILY_BILL_T persistence table."""

    bill_id = models.CharField(max_length=64, unique=True)
    consumer = models.ForeignKey(
        SolarConsumerRecord, on_delete=models.CASCADE, related_name="daily_bills"
    )
    reading_date = models.CharField(max_length=10)
    billing_period = models.CharField(max_length=7)
    reading_status = models.CharField(max_length=32)
    import_kwh = models.FloatField(default=0.0)
    export_kwh = models.FloatField(default=0.0)
    daily_net_kwh = models.FloatField(default=0.0)
    opening_credit_kwh = models.FloatField(default=0.0)
    closing_credit_kwh = models.FloatField(default=0.0)
    billable_import_kwh = models.FloatField(default=0.0)
    provisional_energy_charge = models.FloatField(default=0.0)
    provisional_subsidy = models.FloatField(default=0.0)
    provisional_tod_adjustment = models.FloatField(default=0.0)
    provisional_fixed_charge_memo = models.FloatField(default=0.0)
    provisional_demand_charge_memo = models.FloatField(default=0.0)
    provisional_duty_memo = models.FloatField(default=0.0)
    provisional_payable_energy_only = models.FloatField(default=0.0)
    provisional_total_estimated = models.FloatField(default=0.0)
    slab_breakup = models.JSONField(default=list)
    underperformance_alert = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["reading_date", "id"]


class SolarMonthlySettlementModel(models.Model):
    consumer = models.ForeignKey(
        SolarConsumerRecord, on_delete=models.CASCADE, related_name="settlements"
    )
    billing_period = models.CharField(max_length=7)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("consumer", "billing_period")
        ordering = ["-billing_period"]


# =====================================================================
# UNMANAGED READ-ONLY MODELS FOR EXISTING NEON POSTGRESQL GRID TABLES
# =====================================================================


class GridCircle(models.Model):
    name = models.CharField(max_length=255, unique=True)

    class Meta:
        managed = False
        db_table = "circles"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class GridDistrict(models.Model):
    name = models.CharField(max_length=255, unique=True)
    circle = models.ForeignKey(GridCircle, on_delete=models.DO_NOTHING, related_name="districts")

    class Meta:
        managed = False
        db_table = "districts"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class GridSubstation(models.Model):
    name = models.CharField(max_length=255)
    district = models.ForeignKey(GridDistrict, on_delete=models.DO_NOTHING, related_name="substations")

    class Meta:
        managed = False
        db_table = "substations"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class GridFeeder(models.Model):
    name = models.CharField(max_length=255)
    substation = models.ForeignKey(GridSubstation, on_delete=models.DO_NOTHING, related_name="feeders")

    class Meta:
        managed = False
        db_table = "feeders"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class GridDTR(models.Model):
    name = models.CharField(max_length=255)
    feeder = models.ForeignKey(GridFeeder, on_delete=models.DO_NOTHING, related_name="dtrs")
    capacity_kva = models.FloatField()

    class Meta:
        managed = False
        db_table = "dtrs"
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.capacity_kva} kVA)"


class GridConsumer(models.Model):
    name = models.CharField(max_length=255)
    consumer_no = models.CharField(max_length=64, unique=True)
    dtr = models.ForeignKey(GridDTR, on_delete=models.DO_NOTHING, related_name="consumers")
    category = models.CharField(max_length=64)
    load_kw = models.FloatField()
    created_at = models.DateField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "consumers"
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.consumer_no} · {self.name}"


class GridPowerHierarchy(models.Model):
    circle = models.CharField(max_length=120)
    division = models.CharField(max_length=120)
    subdivision = models.CharField(max_length=120)
    section = models.CharField(max_length=120)

    class Meta:
        managed = False
        db_table = "powerhierarchy"
        ordering = ["id"]


# =====================================================================
# UNIFIED RMS CONSUMER MASTER, MCO & POSTPAID/DAILY READING RECORDS
# =====================================================================


class RMSConsumerAccount(models.Model):
    """Unified Consumer Master for Postpaid, Prepaid, ST/Non-ST, and Solar Net-Meter."""

    consumer_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=255, default="Sector 4, Zone North")
    tariff_category = models.CharField(max_length=32, default="RES-101")
    billing_mode = models.CharField(max_length=16, default="POSTPAID")  # POSTPAID | PREPAID
    consumer_type = models.CharField(max_length=16, default="NON_ST")   # NON_ST | ST
    has_solar_net_meter = models.BooleanField(default=False)
    meter_number = models.CharField(max_length=64, default="MTR-001")
    sanctioned_load_kw = models.FloatField(default=2.0)
    solar_capacity_kw = models.FloatField(default=0.0)
    current_reading = models.FloatField(default=0.0)
    arrear_balance = models.FloatField(default=0.0)
    wallet_balance = models.FloatField(default=0.0)
    security_deposit = models.FloatField(default=0.0)
    current_billing_month = models.CharField(max_length=7, default="2026-12")
    six_month_total_units = models.FloatField(null=True, blank=True)
    prev_month_units = models.FloatField(null=True, blank=True)
    annual_reference_units = models.FloatField(null=True, blank=True)
    status = models.CharField(max_length=24, default="ACTIVE")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.consumer_id} ({self.billing_mode}/{self.consumer_type})"


class MCOEventRecord(models.Model):
    """Meter Change Order (MCO) audit trail for Postpaid->Prepaid, Net-Meter, & Replacement."""

    mco_id = models.CharField(max_length=64, unique=True)
    consumer_id = models.CharField(max_length=64)
    mco_type = models.CharField(max_length=32)  # POSTPAID_TO_PREPAID | NET_METER_CONV | METER_REPLACEMENT
    mco_date = models.CharField(max_length=10)
    old_meter_number = models.CharField(max_length=64, default="")
    old_final_reading = models.FloatField(default=0.0)
    arrear_at_mco = models.FloatField(default=0.0)
    security_deposit = models.FloatField(default=0.0)
    new_meter_number = models.CharField(max_length=64, default="")
    new_initial_reading = models.FloatField(default=0.0)
    remarks = models.CharField(max_length=255, default="")
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


class PostpaidReadingBillRecord(models.Model):
    """Daily / Period Reading Entry & Billing log for Postpaid (ST / Non-ST) consumers."""

    consumer_id = models.CharField(max_length=64)
    reading_date = models.CharField(max_length=10)
    billing_days = models.IntegerField(default=1)
    meter_status = models.CharField(max_length=24, default="OK")  # OK | DEFECTIVE
    assessment_tier = models.CharField(max_length=64, default="Actual Meter Reading")
    previous_reading = models.FloatField(default=0.0)
    current_reading = models.FloatField(default=0.0)
    units_billed = models.FloatField(default=0.0)
    max_demand_kw = models.FloatField(default=0.0)
    billing_demand_kw = models.FloatField(default=0.0)
    ec_calculation = models.CharField(max_length=255, default="")
    gross_ec = models.FloatField(default=0.0)
    ec_subsidy = models.FloatField(default=0.0)
    energy_charge = models.FloatField(default=0.0)
    gross_fc = models.FloatField(default=0.0)
    fc_subsidy = models.FloatField(default=0.0)
    fixed_charge = models.FloatField(default=0.0)
    demand_charge = models.FloatField(default=0.0)
    gross_ed = models.FloatField(default=0.0)
    ed_subsidy = models.FloatField(default=0.0)
    duty = models.FloatField(default=0.0)
    total_amount = models.FloatField(default=0.0)
    remarks = models.CharField(max_length=255, default="-")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-reading_date", "-id"]

