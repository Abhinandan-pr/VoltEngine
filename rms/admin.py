from django.contrib import admin

from .models import (
    GridCircle,
    GridConsumer,
    GridDTR,
    GridDistrict,
    GridFeeder,
    GridSubstation,
    MCOEventRecord,
    PostpaidReadingBillRecord,
    PrepaidConsumerRecord,
    RMSConsumerAccount,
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


@admin.register(TariffCategory)
class TariffCategoryAdmin(admin.ModelAdmin):
    list_display = ("cat_id", "name", "fixed_charge", "demand_rate", "subsidy_rate", "duty_rate")
    search_fields = ("cat_id", "name")


@admin.register(PrepaidConsumerRecord)
class PrepaidConsumerAdmin(admin.ModelAdmin):
    list_display = ("consumer_id", "name", "category_id", "wallet_balance", "arrear_balance", "status", "current_billing_month")
    search_fields = ("consumer_id", "name")
    list_filter = ("category_id", "status")


@admin.register(PrepaidReadingLog)
class PrepaidReadingLogAdmin(admin.ModelAdmin):
    list_display = ("consumer", "reading_date", "total_units", "net_ec", "total_deducted", "wallet_after")
    list_filter = ("reading_date",)


@admin.register(PrepaidLedgerEntry)
class PrepaidLedgerEntryAdmin(admin.ModelAdmin):
    list_display = ("consumer", "entry_date", "entry_type", "amount", "running_balance", "description")
    list_filter = ("entry_type",)


@admin.register(PrepaidSettlementRecord)
class PrepaidSettlementAdmin(admin.ModelAdmin):
    list_display = ("consumer", "month", "created_at")


@admin.register(SolarConsumerRecord)
class SolarConsumerAdmin(admin.ModelAdmin):
    list_display = ("consumer_id", "meter_number", "tariff_category", "billing_cycle", "solar_capacity_kw", "energy_credit_balance_kwh", "status")
    search_fields = ("consumer_id", "meter_number")
    list_filter = ("tariff_category", "status")


@admin.register(SolarDailyEnergyRecordModel)
class SolarDailyEnergyAdmin(admin.ModelAdmin):
    list_display = ("record_id", "consumer", "reading_date", "import_kwh", "export_kwh", "net_energy_kwh", "reading_status", "source_type")
    list_filter = ("reading_status", "source_type")


@admin.register(SolarEnergyLedgerModel)
class SolarEnergyLedgerAdmin(admin.ModelAdmin):
    list_display = ("transaction_id", "consumer", "transaction_date", "opening_credit", "credit_adjustment", "billable_import_kwh", "closing_credit", "transaction_status")
    list_filter = ("transaction_status", "billing_period")


@admin.register(SolarDailyBillModel)
class SolarDailyBillAdmin(admin.ModelAdmin):
    list_display = ("bill_id", "consumer", "reading_date", "billable_import_kwh", "provisional_payable_energy_only", "provisional_total_estimated")


@admin.register(SolarMonthlySettlementModel)
class SolarMonthlySettlementAdmin(admin.ModelAdmin):
    list_display = ("consumer", "billing_period", "created_at")


class ReadOnlyGridAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(GridCircle)
class GridCircleAdmin(ReadOnlyGridAdmin):
    list_display = ("id", "name")


@admin.register(GridDistrict)
class GridDistrictAdmin(ReadOnlyGridAdmin):
    list_display = ("id", "name", "circle")


@admin.register(GridSubstation)
class GridSubstationAdmin(ReadOnlyGridAdmin):
    list_display = ("id", "name", "district")


@admin.register(GridFeeder)
class GridFeederAdmin(ReadOnlyGridAdmin):
    list_display = ("id", "name", "substation")


@admin.register(GridDTR)
class GridDTRAdmin(ReadOnlyGridAdmin):
    list_display = ("id", "name", "feeder", "capacity_kva")


@admin.register(GridConsumer)
class GridConsumerAdmin(ReadOnlyGridAdmin):
    list_display = ("consumer_no", "name", "category", "load_kw", "dtr")
    search_fields = ("consumer_no", "name")
    list_filter = ("category",)


@admin.register(RMSConsumerAccount)
class RMSConsumerAccountAdmin(admin.ModelAdmin):
    list_display = ("consumer_id", "name", "billing_mode", "consumer_type", "has_solar_net_meter", "tariff_category", "sanctioned_load_kw", "wallet_balance", "arrear_balance")
    search_fields = ("consumer_id", "name", "meter_number")
    list_filter = ("billing_mode", "consumer_type", "has_solar_net_meter", "tariff_category")


@admin.register(MCOEventRecord)
class MCOEventRecordAdmin(admin.ModelAdmin):
    list_display = ("mco_id", "consumer_id", "mco_type", "mco_date", "old_meter_number", "new_meter_number", "old_final_reading", "arrear_at_mco")
    list_filter = ("mco_type",)


@admin.register(PostpaidReadingBillRecord)
class PostpaidReadingBillAdmin(admin.ModelAdmin):
    list_display = ("consumer_id", "reading_date", "meter_status", "units_billed", "total_amount", "assessment_tier")
    list_filter = ("meter_status",)
