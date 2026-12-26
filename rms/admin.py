from django.contrib import admin

from .models import (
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
