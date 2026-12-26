"""Unit and API tests for SolarNet 360 net-metering daily accounting & monthly settlement."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from billing.solar_daily import SolarDailyAccountingEngine
from billing.solar_monthly import SolarMonthlySettlementEngine
from http_api import app
from models.solar import SolarConsumer


SAMPLE_TARIFF = {
    "slabs": [
        {"upto": 50, "rate": 3.10},
        {"upto": 100, "rate": 3.60},
        {"upto": None, "rate": 4.10},
    ],
    "fixed_charge": 120.0,
    "duty_rate": 0.05,
    "subsidy_rate": 0.0,
    "demand_rate": 250.0,
    "excess_demand_multiplier": 1.5,
}


def _make_consumer(**overrides) -> SolarConsumer:
    params = dict(
        consumer_id="SOL-100245",
        meter_number="SM-NET-5KW-01",
        solar_connection_flag=True,
        tariff_category="RES-101",
        solar_commissioning_date="2026-01-01",
        billing_cycle="2026-12",
        sanctioned_load_kw=5.0,
        solar_capacity_kw=5.0,
        energy_credit_balance_kwh=0.0,
    )
    params.update(overrides)
    return SolarConsumer(**params)


def test_scenarios_import_export_and_zero_net():
    engine = SolarDailyAccountingEngine()

    # Scenario A: Import exceeds export (20 - 12 = +8 net import)
    c_a = _make_consumer(consumer_id="SOL-A")
    res_a = engine.process_daily_reading(
        c_a, SAMPLE_TARIFF, "2026-12-01", daily_import_kwh=20.0, daily_export_kwh=12.0
    )
    assert res_a["status"] == "POSTED"
    assert res_a["energy_record"]["net_energy_kwh"] == 8.0
    assert res_a["ledger_entry"]["billable_import_kwh"] == 8.0
    assert res_a["ledger_entry"]["closing_credit"] == 0.0

    # Scenario B: Export exceeds import (10 - 18 = -8 net export)
    c_b = _make_consumer(consumer_id="SOL-B")
    res_b = engine.process_daily_reading(
        c_b, SAMPLE_TARIFF, "2026-12-01", daily_import_kwh=10.0, daily_export_kwh=18.0
    )
    assert res_b["energy_record"]["net_energy_kwh"] == -8.0
    assert res_b["ledger_entry"]["closing_credit"] == 8.0
    assert res_b["ledger_entry"]["billable_import_kwh"] == 0.0
    assert res_b["daily_bill"]["provisional_payable_energy_only"] == 0.0

    # Scenario C: Import equals export (15 - 15 = 0)
    c_c = _make_consumer(consumer_id="SOL-C")
    res_c = engine.process_daily_reading(
        c_c, SAMPLE_TARIFF, "2026-12-01", daily_import_kwh=15.0, daily_export_kwh=15.0
    )
    assert res_c["energy_record"]["net_energy_kwh"] == 0.0
    assert res_c["ledger_entry"]["closing_credit"] == 0.0
    assert res_c["ledger_entry"]["billable_import_kwh"] == 0.0


def test_four_day_running_credit_ledger_example():
    """Verify exact 4-day running energy credit sequence from the specification."""
    consumer = _make_consumer()
    engine = SolarDailyAccountingEngine()

    days = [
        ("2026-12-01", 12.0, 18.0, -6.0, 6.0, 0.0),
        ("2026-12-02", 15.0, 10.0, 5.0, 1.0, 0.0),
        ("2026-12-03", 8.0, 14.0, -6.0, 7.0, 0.0),
        ("2026-12-04", 20.0, 12.0, 8.0, 0.0, 1.0),
    ]
    for r_date, imp, exp, expected_net, expected_credit, expected_billable in days:
        res = engine.process_daily_reading(
            consumer, SAMPLE_TARIFF, r_date, daily_import_kwh=imp, daily_export_kwh=exp
        )
        assert res["energy_record"]["net_energy_kwh"] == expected_net
        assert res["ledger_entry"]["closing_credit"] == expected_credit
        assert res["ledger_entry"]["billable_import_kwh"] == expected_billable

    assert consumer.energy_credit_balance_kwh == 0.0


def test_cumulative_delta_rollover_reset_and_missing_validation():
    consumer = _make_consumer(
        last_import_cumulative_kwh=1000.0,
        last_export_cumulative_kwh=500.0,
        meter_register_max_kwh=10000.0,
    )
    engine = SolarDailyAccountingEngine()

    # Valid cumulative delta
    res1 = engine.process_daily_reading(
        consumer,
        SAMPLE_TARIFF,
        "2026-12-01",
        source_type="CUMULATIVE_DELTA",
        import_cumulative_kwh=1012.0,
        export_cumulative_kwh=518.0,
    )
    assert res1["status"] == "POSTED"
    assert res1["energy_record"]["import_kwh"] == 12.0
    assert res1["energy_record"]["export_kwh"] == 18.0
    assert consumer.energy_credit_balance_kwh == 6.0

    # Missing reading must NEVER be interpreted as zero consumption or alter credit
    res_miss = engine.process_daily_reading(
        consumer,
        SAMPLE_TARIFF,
        "2026-12-02",
        meter_status="MISSING",
    )
    assert res_miss["status"] == "NO_POSTING_MISSING_DATA"
    assert res_miss["energy_record"]["import_kwh"] is None
    assert res_miss["energy_record"]["export_kwh"] is None
    assert res_miss["ledger_entry"] is None
    assert consumer.energy_credit_balance_kwh == 6.0

    # Meter reset (unexpected drop without rollover) must fail validation without corrupting balance
    res_reset = engine.process_daily_reading(
        consumer,
        SAMPLE_TARIFF,
        "2026-12-03",
        source_type="CUMULATIVE_DELTA",
        import_cumulative_kwh=100.0,
        export_cumulative_kwh=530.0,
    )
    assert res_reset["status"] == "VALIDATION_FAILED"
    assert res_reset["energy_record"]["reading_status"] == "RESET_DETECTED"
    assert consumer.energy_credit_balance_kwh == 6.0

    # Duplicate reading on an already-verified date must be rejected
    with pytest.raises(ValueError, match="Duplicate reading"):
        engine.process_daily_reading(
            consumer,
            SAMPLE_TARIFF,
            "2026-12-01",
            source_type="CUMULATIVE_DELTA",
            import_cumulative_kwh=1020.0,
            export_cumulative_kwh=520.0,
        )

    # Valid rollover near meter_register_max_kwh
    consumer.last_import_cumulative_kwh = 9990.0
    consumer.last_export_cumulative_kwh = 9995.0
    res_roll = engine.process_daily_reading(
        consumer,
        SAMPLE_TARIFF,
        "2026-12-04",
        source_type="CUMULATIVE_DELTA",
        import_cumulative_kwh=5.0,   # delta = (10000 - 9990) + 5 = 15
        export_cumulative_kwh=15.0,  # delta = (10000 - 9995) + 15 = 20
    )
    assert res_roll["status"] == "POSTED"
    assert res_roll["energy_record"]["reading_status"] == "ROLLOVER"
    assert res_roll["energy_record"]["import_kwh"] == 15.0
    assert res_roll["energy_record"]["export_kwh"] == 20.0
    assert consumer.energy_credit_balance_kwh == 11.0


def test_reversal_and_replacement_correction_keeps_immutable_ledger():
    consumer = _make_consumer()
    engine = SolarDailyAccountingEngine()

    engine.process_daily_reading(
        consumer, SAMPLE_TARIFF, "2026-12-01", daily_import_kwh=10.0, daily_export_kwh=20.0
    )
    assert consumer.energy_credit_balance_kwh == 10.0

    corr = engine.correct_daily_reading(
        consumer,
        SAMPLE_TARIFF,
        "2026-12-01",
        corrected_import_kwh=10.0,
        corrected_export_kwh=14.0,
        reason="MDM register correction",
    )
    assert corr["status"] == "CORRECTED"
    assert consumer.energy_credit_balance_kwh == 4.0

    statuses = [e.transaction_status for e in engine.ledger_entries]
    assert statuses == ["POSTED", "REVERSAL", "REPLACEMENT"]
    rec_statuses = [r.reading_status for r in engine.energy_records]
    assert rec_statuses == ["REVERSED", "VERIFIED"]


def test_underperformance_detection_distinguishes_causes():
    consumer = _make_consumer()
    engine = SolarDailyAccountingEngine()

    for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
        engine.process_daily_reading(
            consumer, SAMPLE_TARIFF, day, daily_import_kwh=10.0, daily_export_kwh=18.0
        )

    # Low export WITHOUT import surge -> Potential plant underperformance
    res_drop = engine.process_daily_reading(
        consumer, SAMPLE_TARIFF, "2026-12-04", daily_import_kwh=10.0, daily_export_kwh=2.0
    )
    assert res_drop["underperformance_alert"]["status"] == "POTENTIAL_PLANT_UNDERPERFORMANCE"
    assert res_drop["underperformance_alert"]["severity"] == "ALERT"

    # Low export WITH healthy generation meter -> Increased self-consumption
    res_self = engine.process_daily_reading(
        consumer,
        SAMPLE_TARIFF,
        "2026-12-05",
        daily_import_kwh=10.0,
        daily_export_kwh=2.0,
        solar_generation_kwh=16.0,
    )
    assert res_self["underperformance_alert"]["status"] == "INCREASED_SELF_CONSUMPTION"

    # Comm failure -> never flagged as plant underperformance
    res_comm = engine.process_daily_reading(
        consumer, SAMPLE_TARIFF, "2026-12-06", meter_status="COMM_FAILURE"
    )
    assert res_comm["underperformance_alert"]["status"] == "COMM_OR_METER_ISSUE"


def test_monthly_regulatory_settlement_and_carry_forward():
    consumer = _make_consumer(energy_credit_balance_kwh=10.0)
    engine = SolarDailyAccountingEngine()

    engine.process_daily_reading(
        consumer, SAMPLE_TARIFF, "2026-12-01", daily_import_kwh=25.0, daily_export_kwh=30.0
    )
    engine.process_daily_reading(
        consumer, SAMPLE_TARIFF, "2026-12-02", daily_import_kwh=60.0, daily_export_kwh=10.0
    )
    engine.process_daily_reading(
        consumer, SAMPLE_TARIFF, "2026-12-03", meter_status="MISSING"
    )

    # Total import = 85, total export = 40, opening credit = 10 -> available = 50 -> net billed = 35 kWh
    settlement = SolarMonthlySettlementEngine().settle(
        consumer=consumer,
        tariff=SAMPLE_TARIFF,
        billing_period="2026-12",
        energy_records=engine.energy_records,
        ledger_entries=engine.ledger_entries,
        daily_bills=engine.daily_bills,
    )
    assert settlement["total_import_kwh"] == 85.0
    assert settlement["total_export_kwh"] == 40.0
    assert settlement["opening_carry_forward_credit_kwh"] == 10.0
    assert settlement["net_billed_units_kwh"] == 35.0
    assert settlement["closing_carry_forward_credit_kwh"] == 0.0
    assert settlement["missing_reading_dates"] == ["2026-12-03"]
    assert settlement["net_energy_charge"] == round(35.0 * 3.10, 2)
    assert settlement["fixed_charge"] == 120.0
    assert settlement["next_billing_period"] == "2027-01"
    assert consumer.billing_cycle == "2027-01"


def test_tod_and_abnormal_delta_validation():
    consumer = _make_consumer()
    engine = SolarDailyAccountingEngine()

    # Abnormal delta exceeds default solar/load cap -> rejected without ledger mutation
    res_abn = engine.process_daily_reading(
        consumer, SAMPLE_TARIFF, "2026-12-01", daily_import_kwh=500.0, daily_export_kwh=10.0
    )
    assert res_abn["status"] == "VALIDATION_FAILED"
    assert res_abn["energy_record"]["reading_status"] == "ABNORMAL_DELTA"
    assert consumer.energy_credit_balance_kwh == 0.0

    # ToD matching adjustment on billable import
    res_tod = engine.process_daily_reading(
        consumer,
        {**SAMPLE_TARIFF, "tod_peak_surcharge": 0.10, "tod_offpeak_rebate": 0.20},
        "2026-12-02",
        daily_import_kwh=15.0,
        daily_export_kwh=5.0,
        tod_import={"normal": 5.0, "offpeak": 2.0, "peak": 8.0},
        tod_export={"normal": 2.0, "offpeak": 2.0, "peak": 1.0},
    )
    assert res_tod["status"] == "POSTED"
    assert res_tod["daily_bill"]["billable_import_kwh"] == 10.0
    # peak net = 7 * 3.10 * 0.10 = 2.17
    assert res_tod["daily_bill"]["provisional_tod_adjustment"] == 2.17


def test_http_api_solar_endpoints(monkeypatch):
    monkeypatch.setenv("VOLTENGINE_API_KEYS", "test-secret-key")
    monkeypatch.setenv("VOLTENGINE_ALLOWED_IPS", "127.0.0.1")

    payload = {
        "consumer": {
            "consumer_id": "SOL-API-1",
            "meter_number": "SM-999",
            "solar_connection_flag": True,
            "tariff_category": "RES-101",
            "billing_cycle": "2026-12",
            "sanctioned_load_kw": 5.0,
            "solar_capacity_kw": 5.0,
            "energy_credit_balance_kwh": 0.0,
        },
        "tariff": {
            "slabs": [
                {"upto": 50, "rate": 3.1},
                {"upto": 100, "rate": 3.6},
                {"upto": None, "rate": 4.1},
            ],
            "fixed_charge": 120.0,
            "duty_rate": 0.05,
            "dps_monthly_rate": 0.015,
            "demand_rate": 250.0,
            "excess_demand_multiplier": 1.5,
        },
        "reading_date": "2026-12-01",
        "source_type": "INTERVAL",
        "daily_import_kwh": 12.0,
        "daily_export_kwh": 18.0,
    }

    async def _run():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/v1/solar/daily",
                json=payload,
                headers={"X-API-Key": "test-secret-key"},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["status"] == "POSTED"
            assert body["energy_record"]["net_energy_kwh"] == -6.0
            assert body["ledger_entry"]["closing_credit"] == 6.0

            m_resp = await client.post(
                "/v1/solar/monthly",
                json={
                    "consumer": payload["consumer"],
                    "tariff": payload["tariff"],
                    "billing_period": "2026-12",
                    "energy_records": [body["energy_record"]],
                    "ledger_entries": [body["ledger_entry"]],
                    "daily_bills": [body["daily_bill"]],
                },
                headers={"X-API-Key": "test-secret-key"},
            )
            assert m_resp.status_code == 200, m_resp.text
            m_body = m_resp.json()
            assert m_body["closing_carry_forward_credit_kwh"] == 6.0
            assert m_body["net_billed_units_kwh"] == 0.0

    asyncio.run(_run())
