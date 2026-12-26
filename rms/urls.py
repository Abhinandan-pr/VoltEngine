from django.urls import path

from . import views

app_name = "rms"

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("", views.overview, name="overview"),
    path("mode/toggle/", views.toggle_mode, name="toggle_mode"),
    path("demo/seed/", views.seed_demo, name="seed_demo"),

    # Unified RMS Consumer Master, Reading Entry & MCO
    path("consumers/", views.consumers_master, name="consumers"),
    path("consumers/register/", views.consumer_register, name="consumer_register"),
    path("consumers/import-neon/", views.consumer_import_neon, name="consumer_import_neon"),
    path("readings/", views.reading_entry_view, name="readings"),
    path("readings/submit/", views.reading_entry_submit, name="reading_submit"),
    path("mco/", views.mco_view, name="mco"),
    path("mco/postpaid-to-prepaid/", views.mco_postpaid_to_prepaid, name="mco_p2p"),
    path("mco/net-meter/", views.mco_net_meter, name="mco_net_meter"),
    path("mco/replace/", views.mco_replace, name="mco_replace"),

    # Utility Grid Directory
    path("grid/", views.grid_directory, name="grid"),
    path("grid/onboard-solar/", views.grid_onboard_solar, name="grid_onboard_solar"),
    path("grid/onboard-prepaid/", views.grid_onboard_prepaid, name="grid_onboard_prepaid"),

    # SolarNet 360
    path("solar/", views.solar_dashboard, name="solar"),
    path("solar/register/", views.solar_register, name="solar_register"),
    path("solar/daily/", views.solar_daily_submit, name="solar_daily"),
    path("solar/correct/", views.solar_correct, name="solar_correct"),
    path("solar/settle/", views.solar_settle, name="solar_settle"),
    path(
        "solar/pdf/<str:consumer_id>/<str:billing_period>/",
        views.solar_settlement_pdf,
        name="solar_pdf",
    ),

    # Prepaid Simulator
    path("prepaid/", views.prepaid_dashboard, name="prepaid"),
    path("prepaid/dps-preview/", views.prepaid_dps_preview, name="prepaid_dps_preview"),
    path("prepaid/migrate/", views.prepaid_migrate, name="prepaid_migrate"),
    path("prepaid/dcc/", views.prepaid_dcc_submit, name="prepaid_dcc"),
    path("prepaid/recharge/", views.prepaid_recharge, name="prepaid_recharge"),
    path("prepaid/finance-txn/", views.prepaid_finance_txn, name="prepaid_finance_txn"),
    path("prepaid/arrear/", views.prepaid_arrear, name="prepaid_arrear"),
    path("prepaid/settle/", views.prepaid_settle, name="prepaid_settle"),
    path(
        "prepaid/pdf/conversion/<str:consumer_id>/",
        views.prepaid_conversion_pdf,
        name="prepaid_conversion_pdf",
    ),
    path(
        "prepaid/pdf/settlement/<str:consumer_id>/<str:month>/",
        views.prepaid_settlement_pdf,
        name="prepaid_settlement_pdf",
    ),

    # Regulatory Assessments & Services
    path("assessments/", views.assessments_view, name="assessments"),
    path("assessments/amend/", views.amend_master_data, name="amend_master_data"),
    path("assessments/defective-meter/", views.calc_defective_meter, name="calc_defective_meter"),
    path("assessments/demand/", views.calc_demand_floor, name="calc_demand_floor"),
    path("assessments/lfdh/", views.calc_lfdh, name="calc_lfdh"),

    # Masters & API Guide
    path("tariffs/", views.tariffs_view, name="tariffs"),
    path("tariffs/generate/", views.tariff_generate_random, name="tariff_generate"),
    path("api-guide/", views.api_guide_view, name="api_guide"),
    path("api-guide/pdf/", views.api_guide_pdf, name="api_guide_pdf"),
]
