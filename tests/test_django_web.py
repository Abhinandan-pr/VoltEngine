"""Integration tests for the VoltEngine & SolarNet 360 Django web UI."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "voltengine_web.settings")

import django

django.setup()

import pytest
from django.core.management import call_command
from django.db import connections
from django.test import Client, override_settings

from rms.models import (
    PrepaidConsumerRecord,
    SolarConsumerRecord,
    SolarDailyEnergyRecordModel,
    SolarEnergyLedgerModel,
)


@pytest.fixture
def django_client(tmp_path):
    db_path = str(tmp_path / "test_db.sqlite3")
    connections.close_all()
    original_name = connections.databases["default"]["NAME"]
    connections.databases["default"]["NAME"] = db_path
    try:
        call_command("migrate", verbosity=0)
        yield Client()
    finally:
        connections.close_all()
        connections.databases["default"]["NAME"] = original_name


def test_overview_healthz_and_demo_seed(django_client):
    resp_health = django_client.get("/healthz")
    assert resp_health.status_code == 200
    assert resp_health.json()["status"] == "ok"

    # Switch to DB mode for ORM persistence test
    django_client.post("/mode/toggle/", {"mode": "db", "next": "/"})

    resp_home = django_client.get("/")
    assert resp_home.status_code == 200
    assert b"VoltEngine RMS" in resp_home.content

    resp_seed = django_client.post("/demo/seed/", {"next": "/"}, follow=True)
    assert resp_seed.status_code == 200
    assert SolarConsumerRecord.objects.filter(consumer_id="SOL-100245").exists()
    assert PrepaidConsumerRecord.objects.filter(consumer_id="PRE-KNO-001").exists()
    sol = SolarConsumerRecord.objects.get(consumer_id="SOL-100245")
    assert sol.energy_credit_balance_kwh == 0.0
    assert SolarDailyEnergyRecordModel.objects.filter(consumer=sol).count() == 4


def test_session_mode_zero_db_writes(django_client):
    # Default mode without DATABASE_URL is session mode (or switch explicitly)
    toggle = django_client.post("/mode/toggle/", {"mode": "session", "next": "/"}, follow=True)
    assert toggle.status_code == 200
    assert b"Session Mode" in toggle.content

    # Seed demo in session mode -> must NOT write to DB tables
    django_client.post("/demo/seed/", {"next": "/"})
    assert SolarConsumerRecord.objects.count() == 0
    assert PrepaidConsumerRecord.objects.count() == 0

    # Solar dashboard, daily posting, reversal, settlement & PDF all work in session mode
    solar_view = django_client.get("/solar/?consumer=SOL-100245")
    assert solar_view.status_code == 200
    assert b"SOL-100245" in solar_view.content

    django_client.post(
        "/solar/daily/",
        {
            "consumer_id": "SOL-100245",
            "reading_date": "2026-12-05",
            "source_type": "INTERVAL",
            "meter_status": "OK",
            "daily_import_kwh": "10.0",
            "daily_export_kwh": "20.0",
            "max_demand_kw": "3.0",
        },
    )
    django_client.post(
        "/solar/settle/",
        {"consumer_id": "SOL-100245", "recorded_max_demand_kw": "3.0"},
    )
    pdf_resp = django_client.get("/solar/pdf/SOL-100245/2026-12/")
    assert pdf_resp.status_code == 200
    assert pdf_resp.content.startswith(b"%PDF")

    # Prepaid dashboard & settlement in session mode
    django_client.post("/prepaid/settle/", {"consumer_id": "PRE-KNO-001"})
    inv_pdf = django_client.get("/prepaid/pdf/settlement/PRE-KNO-001/2026-12/")
    assert inv_pdf.status_code == 200
    assert inv_pdf.content.startswith(b"%PDF")

    # Grid directory gracefully reports disconnected when Neon tables are absent
    grid_resp = django_client.get("/grid/")
    assert grid_resp.status_code == 200
    assert b"Grid Hierarchy" in grid_resp.content

    # Confirm DB still has zero writes
    assert SolarConsumerRecord.objects.count() == 0
    assert PrepaidConsumerRecord.objects.count() == 0


def test_solar_full_django_workflow_and_pdf(django_client):
    django_client.post("/mode/toggle/", {"mode": "db", "next": "/"})
    # 1. Register solar consumer
    reg = django_client.post(
        "/solar/register/",
        {
            "consumer_id": "SOL-WEB-01",
            "meter_number": "SM-WEB-01",
            "name": "Ravi Shankar",
            "tariff_category": "RES-101",
            "billing_cycle": "2026-12",
            "sanctioned_load_kw": "5.0",
            "solar_capacity_kw": "5.0",
            "solar_commissioning_date": "2026-01-01",
            "last_import_cumulative_kwh": "1000.0",
            "last_export_cumulative_kwh": "500.0",
            "energy_credit_balance_kwh": "0.0",
            "meter_register_max_kwh": "0",
        },
        follow=True,
    )
    assert reg.status_code == 200
    assert SolarConsumerRecord.objects.filter(consumer_id="SOL-WEB-01").exists()

    # 2. Submit cumulative delta reading (+12 import, +18 export -> 6 kWh credit)
    d1 = django_client.post(
        "/solar/daily/",
        {
            "consumer_id": "SOL-WEB-01",
            "reading_date": "2026-12-01",
            "source_type": "CUMULATIVE_DELTA",
            "meter_status": "OK",
            "import_cumulative_kwh": "1012.0",
            "export_cumulative_kwh": "518.0",
            "max_demand_kw": "3.0",
        },
        follow=True,
    )
    assert d1.status_code == 200
    sol = SolarConsumerRecord.objects.get(consumer_id="SOL-WEB-01")
    assert sol.energy_credit_balance_kwh == 6.0

    # 3. Missing reading must NOT alter energy credit
    miss = django_client.post(
        "/solar/daily/",
        {
            "consumer_id": "SOL-WEB-01",
            "reading_date": "2026-12-02",
            "source_type": "INTERVAL",
            "meter_status": "MISSING",
        },
        follow=True,
    )
    assert miss.status_code == 200
    sol.refresh_from_db()
    assert sol.energy_credit_balance_kwh == 6.0

    # 4. Reversal & replacement correction on 2026-12-01
    corr = django_client.post(
        "/solar/correct/",
        {
            "consumer_id": "SOL-WEB-01",
            "reading_date": "2026-12-01",
            "corrected_import_kwh": "10.0",
            "corrected_export_kwh": "20.0",
            "reason": "Audit check",
        },
        follow=True,
    )
    assert corr.status_code == 200
    sol.refresh_from_db()
    assert sol.energy_credit_balance_kwh == 10.0
    statuses = list(
        SolarEnergyLedgerModel.objects.filter(consumer=sol).values_list(
            "transaction_status", flat=True
        )
    )
    assert statuses == ["POSTED", "REVERSAL", "REPLACEMENT"]

    # 5. Monthly regulatory settlement + PDF download
    settle = django_client.post(
        "/solar/settle/",
        {"consumer_id": "SOL-WEB-01", "recorded_max_demand_kw": "3.0"},
        follow=True,
    )
    assert settle.status_code == 200
    sol.refresh_from_db()
    assert sol.billing_cycle == "2027-01"

    pdf_resp = django_client.get("/solar/pdf/SOL-WEB-01/2026-12/")
    assert pdf_resp.status_code == 200
    assert pdf_resp["Content-Type"] == "application/pdf"
    assert pdf_resp.content.startswith(b"%PDF")


def test_prepaid_workflow_assessments_tariffs_and_api_guide(django_client):
    django_client.post("/mode/toggle/", {"mode": "db", "next": "/"})
    # Migrate consumer
    mig = django_client.post(
        "/prepaid/migrate/",
        {
            "old_acc": "WEB-101",
            "name": "Meera Devi",
            "address": "Sector 8, Zone West",
            "category_id": "RES-101",
            "old_arrear": "0",
            "security_dep": "1000",
            "load_kw": "2.0",
            "prev_r": "100",
            "mig_r": "150",
            "mig_date": "2026-12-01",
            "dps_principal": "2000",
            "prior_due_date": "2026-10-01",
            "recovery_days": "365",
        },
        follow=True,
    )
    assert mig.status_code == 200
    assert PrepaidConsumerRecord.objects.filter(consumer_id="PRE-WEB-101").exists()

    # Conversion PDF
    conv_pdf = django_client.get("/prepaid/pdf/conversion/PRE-WEB-101/")
    assert conv_pdf.status_code == 200
    assert conv_pdf.content.startswith(b"%PDF")

    # Recharge, Daily DCC, Monthly Settlement & PDF
    django_client.post("/prepaid/recharge/", {"consumer_id": "PRE-WEB-101", "amount": "500"})
    django_client.post(
        "/prepaid/dcc/",
        {
            "consumer_id": "PRE-WEB-101",
            "reading_date": "2026-12-02",
            "units_normal": "3",
            "units_offpeak": "4",
            "units_peak": "2",
            "max_demand": "1.5",
        },
    )
    django_client.post("/prepaid/settle/", {"consumer_id": "PRE-WEB-101"})
    inv_pdf = django_client.get("/prepaid/pdf/settlement/PRE-WEB-101/2026-12/")
    assert inv_pdf.status_code == 200
    assert inv_pdf.content.startswith(b"%PDF")

    # HTMX DPS preview & regulatory assessments
    dps_resp = django_client.post(
        "/prepaid/dps-preview/",
        {
            "dps_principal": "3000",
            "prior_due_date": "2026-10-01",
            "mig_date": "2026-12-01",
        },
    )
    assert dps_resp.status_code == 200
    assert b"Estimated DPS" in dps_resp.content

    def_resp = django_client.post(
        "/assessments/defective-meter/",
        {
            "meter_event": "Defective",
            "history_months": "12",
            "history_units": "2400",
            "billed_units": "50",
            "out_of_order_date": "2026-11-01",
            "replacement_date": "2026-11-21",
            "minimum_units": "0",
            "check_units": "0",
        },
    )
    assert def_resp.status_code == 200
    assert b"Assessed Units" in def_resp.content

    dem_resp = django_client.post(
        "/assessments/demand/", {"recorded_md": "2.0", "contract_demand": "5.0"}
    )
    assert dem_resp.status_code == 200
    assert b"3.75 kW" in dem_resp.content

    lfdh_resp = django_client.post(
        "/assessments/lfdh/",
        {
            "lfdh_load": "2.0",
            "lfdh_category": "Domestic power",
            "lfdh_days": "30",
            "lfdh_hours": "12",
        },
    )
    assert lfdh_resp.status_code == 200
    assert b"216.00 kWh" in lfdh_resp.content

    assert django_client.get("/tariffs/").status_code == 200
    assert django_client.get("/api-guide/").status_code == 200
    api_pdf = django_client.get("/api-guide/pdf/")
    assert api_pdf.status_code == 200
    pdf_data = b"".join(api_pdf.streaming_content)
    api_pdf.close()
    assert pdf_data.startswith(b"%PDF")


def test_defective_three_tier_fallback_logic():
    from billing.simulator_engines import assess_defective_daily_units

    t1 = assess_defective_daily_units(
        days_in_month=30,
        billing_days=1,
        six_month_total_units=1800.0,
        prev_month_units=240.0,
        annual_reference_units=3600.0,
    )
    assert t1["tier"].startswith("Tier 1")
    assert t1["units"] == 10.0

    t2 = assess_defective_daily_units(
        days_in_month=30,
        billing_days=1,
        six_month_total_units=None,
        prev_month_units=240.0,
        annual_reference_units=3600.0,
    )
    assert t2["tier"].startswith("Tier 2")
    assert t2["units"] == 8.0

    t3 = assess_defective_daily_units(
        days_in_month=30,
        billing_days=2,
        six_month_total_units=None,
        prev_month_units=None,
        annual_reference_units=3600.0,
    )
    assert t3["tier"].startswith("Tier 3")
    assert t3["units"] == 20.0


def test_rms_consumer_master_reading_entry_and_mco_session_and_db(django_client):
    from rms.models import MCOEventRecord, PostpaidReadingBillRecord, RMSConsumerAccount

    for mode in ("session", "db"):
        django_client.post("/mode/toggle/", {"mode": mode, "next": "/consumers/"})

        # 1. Register Postpaid Non-ST & Postpaid ST consumers
        r1 = django_client.post(
            "/consumers/register/",
            {
                "consumer_id": f"POST-{mode}-1",
                "name": "Postpaid Non-ST",
                "tariff_category": "RES-101",
                "billing_mode": "POSTPAID",
                "consumer_type": "NON_ST",
                "meter_number": "MTR-100",
                "sanctioned_load_kw": "2.0",
                "current_reading": "400.0",
                "arrear_balance": "500.0",
                "security_deposit": "1000.0",
                "six_month_total_units": "1800.0",
            },
            follow=True,
        )
        assert r1.status_code == 200

        r2 = django_client.post(
            "/consumers/register/",
            {
                "consumer_id": f"ST-{mode}-1",
                "name": "ST Industrial",
                "tariff_category": "IND-401",
                "billing_mode": "POSTPAID",
                "consumer_type": "ST",
                "meter_number": "MTR-ST-1",
                "sanctioned_load_kw": "20.0",
                "current_reading": "1000.0",
            },
            follow=True,
        )
        assert r2.status_code == 200

        # 2. Postpaid ST reading entry (actual reading -> 75% of 20 kW = 15 kW billing demand)
        st_read = django_client.post(
            "/readings/submit/",
            {
                "consumer_id": f"ST-{mode}-1",
                "reading_date": "2026-12-05",
                "billing_days": "1",
                "meter_status": "OK",
                "entry_mode": "CUMULATIVE",
                "current_reading": "1050.0",
                "max_demand_kw": "10.0",
            },
            follow=True,
        )
        assert st_read.status_code == 200
        assert b"1000.00" in st_read.content and b"1050.00" in st_read.content

        # 3. Postpaid Defective reading entry (uses Tier 1: 6-month avg 1800/6/31)
        def_read = django_client.post(
            "/readings/submit/",
            {
                "consumer_id": f"POST-{mode}-1",
                "reading_date": "2026-12-05",
                "billing_days": "1",
                "meter_status": "DEFECTIVE",
                "max_demand_kw": "2.0",
            },
            follow=True,
        )
        assert def_read.status_code == 200
        assert b"Tier 1: 6-Month Average" in def_read.content

        # 4. MCO: Postpaid -> Prepaid (MC Data screen)
        mco_p2p = django_client.post(
            "/mco/postpaid-to-prepaid/",
            {
                "consumer_id": f"POST-{mode}-1",
                "mco_date": "2026-12-06",
                "old_meter_number": "MTR-100",
                "prev_billed_reading": "400.0",
                "old_final_reading": "450.0",
                "arrear_at_mco": "500.0",
                "security_deposit": "1000.0",
                "new_meter_number": "SM-PRE-100",
                "new_initial_reading": "0.0",
                "recovery_days": "365",
            },
            follow=True,
        )
        assert mco_p2p.status_code == 200
        assert b"PREPAID" in mco_p2p.content or b"converted to PREPAID" in mco_p2p.content

        # 5. Prepaid Reading Entry with Reading Available = NO (Non-Com keeps same reading)
        noncom_read = django_client.post(
            "/readings/submit/",
            {
                "consumer_id": f"POST-{mode}-1",
                "reading_date": "2026-12-07",
                "reading_available": "no",
                "meter_status": "OK",
                "entry_mode": "CUMULATIVE",
                "max_demand_kw": "2.0",
            },
            follow=True,
        )
        assert noncom_read.status_code == 200
        assert b"Non-Com" in noncom_read.content

        # 6. MCO: Enable Solar Net-Metering on consumer & submit solar reading via Reading Entry
        mco_net = django_client.post(
            "/mco/net-meter/",
            {
                "consumer_id": f"POST-{mode}-1",
                "mco_date": "2026-12-08",
                "new_meter_number": "SM-NET-100",
                "solar_capacity_kw": "5.0",
                "initial_import_cumulative": "0.0",
                "initial_export_cumulative": "0.0",
            },
            follow=True,
        )
        assert mco_net.status_code == 200

        sol_read = django_client.post(
            "/readings/submit/",
            {
                "consumer_id": f"POST-{mode}-1",
                "reading_date": "2026-12-09",
                "reading_available": "yes",
                "meter_status": "OK",
                "entry_mode": "SOLAR_NET_METER",
                "solar_source_type": "INTERVAL",
                "daily_import_kwh": "10.0",
                "daily_export_kwh": "16.0",
                "max_demand_kw": "2.0",
            },
            follow=True,
        )
        assert sol_read.status_code == 200
        assert b"6.00 kWh" in sol_read.content

        if mode == "session":
            # Verify Session Mode made zero writes to RMS DB tables
            assert RMSConsumerAccount.objects.count() == 0
            assert MCOEventRecord.objects.count() == 0
            assert PostpaidReadingBillRecord.objects.count() == 0
        else:
            assert RMSConsumerAccount.objects.filter(consumer_id="POST-db-1", has_solar_net_meter=True).exists()
            assert MCOEventRecord.objects.filter(consumer_id="POST-db-1").count() == 2
            assert PostpaidReadingBillRecord.objects.filter(consumer_id="ST-db-1").count() == 1


def test_solar_consumer_available_on_every_screen_out_of_the_box(django_client):
    # Fresh session with zero clicks -> SOL-100245 must be available on every screen
    for path in ("/", "/consumers/", "/readings/", "/mco/?tab=replace", "/solar/", "/prepaid/", "/assessments/"):
        resp = django_client.get(path)
        assert resp.status_code == 200
        assert b"SOL-100245" in resp.content, f"SOL-100245 missing on {path}"
    mco_p2p = django_client.get("/mco/?tab=p2p")
    assert mco_p2p.status_code == 200
    assert b"C-POST-101" in mco_p2p.content


def test_full_dcc_columns_subsidies_finance_and_random_tariff(django_client):
    # Test Recharge Cancellation, Cr/Dr Adj, Virtual VC, EC/ED/FC Subsidies & Random Tariff
    django_client.post("/mode/toggle/", {"mode": "session", "next": "/tariffs/"})

    # Generate synthetic random tariff
    trf = django_client.post("/tariffs/generate/", {"cat_id": "TRF-888", "name": "Synthetic Test"}, follow=True)
    assert trf.status_code == 200
    assert b"TRF-888" in trf.content

    # Seed & run reading on PRE-KNO-001 (RES-101 has EC, ED, and FC subsidies)
    django_client.get("/")
    dcc_read = django_client.post(
        "/readings/submit/",
        {
            "consumer_id": "PRE-KNO-001",
            "reading_date": "2026-12-05",
            "reading_available": "yes",
            "meter_status": "OK",
            "entry_mode": "CUMULATIVE",
            "current_reading": "470.0",
            "max_demand_kw": "2.0",
        },
        follow=True,
    )
    assert dcc_read.status_code == 200
    assert b"EC Calculation" in dcc_read.content
    assert b"Rech. Cancel" in dcc_read.content
    assert b"Virtual VC" in dcc_read.content
    assert b"Curr. Assessment" in dcc_read.content

    # Post Recharge Cancellation, Cr/Dr Adjustment, and Virtual VC
    for ev, amt, note in (
        ("RECHARGE_CANCEL", "50.0", "Cheque bounce cancel"),
        ("CR_DR_ADJ", "25.0", "Billing credit adj"),
        ("VIRTUAL_VC", "-10.0", "Virtual VC debit"),
    ):
        resp = django_client.post(
            "/prepaid/finance-txn/",
            {
                "consumer_id": "PRE-KNO-001",
                "event_type": ev,
                "txn_date": "2026-12-06",
                "amount": amt,
                "remarks": note,
            },
            follow=True,
        )
        assert resp.status_code == 200
        assert note.encode() in resp.content
