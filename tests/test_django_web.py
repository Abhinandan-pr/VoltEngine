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
    assert b"Bihar Grid Hierarchy" in grid_resp.content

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
            "tariff_category": "DS-II",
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
            "address": "Gaya, Bihar",
            "category_id": "DS-II",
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

    # HTMX DPS preview & Bihar assessments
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
