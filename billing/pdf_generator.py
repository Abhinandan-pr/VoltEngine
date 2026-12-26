"""Shared FPDF invoice and statement generators for VoltEngine & SolarNet 360."""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from typing import Any, Dict

try:
    from fpdf import FPDF
    HAS_FPDF = True
except ImportError:
    HAS_FPDF = False
    FPDF = None


class PDFGenerator:
    """Generates conversion bills, monthly prepaid invoices, and solar settlement PDFs."""

    @staticmethod
    def _draw_section_header(pdf: Any, title: str) -> None:
        pdf.set_font("Arial", "B", 11)
        pdf.set_fill_color(32, 74, 135)
        pdf.set_text_color(255, 255, 255)
        pdf.cell(190, 8, f"  {title}", border=1, ln=True, fill=True)
        pdf.set_text_color(0, 0, 0)

    @staticmethod
    def _draw_row(
        pdf: Any,
        col1: Any,
        col2: Any,
        col3: Any = "",
        col4: Any = "",
        is_bold: bool = False,
        fill: bool = False,
    ) -> None:
        pdf.set_font("Arial", "B" if is_bold else "", 10)
        if fill:
            pdf.set_fill_color(240, 240, 240)

        if col3 == "" and col4 == "":
            pdf.cell(140, 7, f"  {col1}", border=1, fill=fill)
            pdf.cell(50, 7, f"{col2}  ", border=1, ln=True, align="R", fill=fill)
        else:
            pdf.cell(70, 7, f"  {col1}", border=1, fill=fill)
            pdf.cell(40, 7, f"{col2}  ", border=1, align="R", fill=fill)
            pdf.cell(40, 7, f"{col3}  ", border=1, align="R", fill=fill)
            pdf.cell(40, 7, f"{col4}  ", border=1, ln=True, align="R", fill=fill)

    @staticmethod
    def _get_clean_pdf_bytes(pdf: Any) -> bytes:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
            temp_path = tmp.name
        try:
            try:
                pdf.output(temp_path)
            except Exception:
                pdf.output(name=temp_path, dest="F")
            with open(temp_path, "rb") as f:
                return f.read()
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    @staticmethod
    def generate_conversion_bill(consumer: Any, details: Dict[str, Any]) -> bytes:
        if not HAS_FPDF:
            return b"FPDF not installed."
        pdf = FPDF()
        pdf.add_page()

        pdf.set_font("Arial", "B", 16)
        pdf.set_text_color(32, 74, 135)
        pdf.cell(0, 10, "VOLTENGINE DISCOM UTILITY", ln=True, align="C")
        pdf.set_font("Arial", "B", 12)
        pdf.cell(0, 8, "NORMAL-TO-SMART CONVERSION BILL", ln=True, align="C")
        pdf.set_text_color(0, 0, 0)
        pdf.ln(5)

        pdf.set_font("Arial", "", 10)
        pdf.cell(40, 7, "Consumer ID:", border=1)
        pdf.cell(150, 7, f" {consumer.consumer_id}", border=1, ln=True)
        pdf.cell(40, 7, "Consumer Name:", border=1)
        pdf.cell(150, 7, f" {consumer.name}", border=1, ln=True)
        pdf.cell(40, 7, "Address:", border=1)
        pdf.cell(150, 7, f" {consumer.address}", border=1, ln=True)
        pdf.cell(40, 7, "Category & Load:", border=1)
        pdf.cell(150, 7, f" {consumer.category_id} | {consumer.load_kw} KW", border=1, ln=True)
        pdf.cell(40, 7, "Conversion Date:", border=1)
        pdf.cell(150, 7, f" {details['mig_date']}", border=1, ln=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "A. UNBILLED PERIOD CALCULATION (FLAT RATE)")
        PDFGenerator._draw_row(pdf, "Previous Billed Reading", details["prev_r"])
        PDFGenerator._draw_row(pdf, "Conversion Day Reading", details["mig_r"], fill=True)
        PDFGenerator._draw_row(pdf, "Units for Unbilled Period", details["units"], is_bold=True)

        pdf.set_font("Arial", "B", 10)
        pdf.set_fill_color(220, 220, 220)
        pdf.cell(190, 7, "  Detail Breakdown:", border=1, ln=True, fill=True)

        for slab in details["slab_breakdown"]:
            PDFGenerator._draw_row(pdf, f"   {slab['desc']}", f"Rs. {slab['charge']:.2f}")

        PDFGenerator._draw_row(pdf, "Gross Energy Charge:", f"Rs. {details['gross_ec']:.2f}", is_bold=True, fill=True)
        PDFGenerator._draw_row(pdf, "Less: Subsidy:", f"-Rs. {details['subsidy']:.2f}")
        PDFGenerator._draw_row(pdf, "Fixed Charges (Prorated):", f"Rs. {details['fc']:.2f}")
        PDFGenerator._draw_row(pdf, "Electricity Duty:", f"Rs. {details['duty']:.2f}")
        PDFGenerator._draw_row(pdf, "DPS (Delayed Payment Surcharge):", f"Rs. {details.get('dps', 0):.2f}")
        PDFGenerator._draw_row(pdf, "Total Unbilled Amount:", f"Rs. {details['total_unbilled']:.2f}", is_bold=True, fill=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "B. ACCOUNT RECONCILIATION")
        PDFGenerator._draw_row(pdf, "Old Arrear:", f"Rs. {details['old_arrear']:.2f}")
        PDFGenerator._draw_row(pdf, "Add: Unbilled Amount:", f"Rs. {details['total_unbilled']:.2f}")
        total_out = details["old_arrear"] + details["total_unbilled"]
        PDFGenerator._draw_row(pdf, "Total Outstanding:", f"Rs. {total_out:.2f}", is_bold=True, fill=True)
        PDFGenerator._draw_row(pdf, "Less: Security Deposit:", f"-Rs. {details['sec_dep']:.2f}")

        pdf.set_font("Arial", "B", 11)
        pdf.set_fill_color(32, 74, 135)
        pdf.set_text_color(255, 255, 255)
        pdf.cell(140, 8, "  OPENING ARREAR (Prepaid):", border=1, fill=True)
        pdf.cell(50, 8, f"Rs. {consumer.arrear_balance:.2f}  ", border=1, ln=True, align="R", fill=True)
        pdf.cell(140, 8, "  OPENING WALLET BALANCE:", border=1, fill=True)
        pdf.cell(50, 8, f"Rs. {consumer.wallet_balance:.2f}  ", border=1, ln=True, align="R", fill=True)
        pdf.set_text_color(0, 0, 0)

        pdf.ln(5)
        pdf.set_font("Arial", "B", 10)
        pdf.cell(190, 6, "Remarks:", ln=True)
        pdf.set_font("Arial", "", 10)
        inst_daily = (
            consumer.installment.get("daily", 0)
            if isinstance(getattr(consumer, "installment", None), dict)
            else getattr(consumer, "installment_daily", 0)
        )
        pdf.cell(190, 6, f"   * Recovery Days: {details['rec_days']} Days", ln=True)
        pdf.cell(190, 6, f"   * Installment Per Day: Rs. {inst_daily:.2f}", ln=True)

        return PDFGenerator._get_clean_pdf_bytes(pdf)

    @staticmethod
    def generate_settlement_bill(consumer: Any, res: Dict[str, Any]) -> bytes:
        if not HAS_FPDF:
            return b"FPDF not installed."
        pdf = FPDF()
        pdf.add_page()

        pdf.set_font("Arial", "B", 16)
        pdf.set_text_color(32, 74, 135)
        pdf.cell(0, 10, "VOLTENGINE DISCOM", ln=True, align="C")
        pdf.set_font("Arial", "B", 12)
        pdf.cell(0, 8, "MONTHLY PREPAID SETTLEMENT INVOICE", ln=True, align="C")
        pdf.set_text_color(0, 0, 0)
        pdf.ln(2)

        pdf.set_font("Arial", "", 10)
        pdf.cell(95, 7, f" Billing Month : {res['month']}", border=1)
        pdf.cell(95, 7, f" Invoice Date : {datetime.now().strftime('%d-%m-%Y')}", border=1, ln=True)
        pdf.cell(95, 7, f" Consumer ID : {consumer.consumer_id}", border=1)
        pdf.cell(95, 7, f" Category : {consumer.category_id} | Load: {consumer.load_kw}KW", border=1, ln=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "A. ACTUAL MONTHLY CHARGES (SHADOW BILL)")
        PDFGenerator._draw_row(pdf, "Total Units (KWh)", f"{res['units']:.2f} KWh", is_bold=True, fill=True)

        pdf.set_font("Arial", "I", 9)
        PDFGenerator._draw_row(pdf, "   - Normal Slot (23:00 - 09:00)", f"{res.get('total_norm', 0):.2f} KWh")
        PDFGenerator._draw_row(pdf, "   - Off-Peak Slot (09:00 - 17:00)", f"{res.get('total_offpeak', 0):.2f} KWh")
        PDFGenerator._draw_row(pdf, "   - Peak Slot (17:00 - 23:00)", f"{res.get('total_peak', 0):.2f} KWh")
        pdf.set_font("Arial", "", 10)

        PDFGenerator._draw_row(pdf, "Gross Energy Charge (Inc. ToD)", f"Rs. {res['gross_ec']:.2f}")
        PDFGenerator._draw_row(pdf, "Less: Govt Subsidy", f"-Rs. {res['subsidy']:.2f}")
        PDFGenerator._draw_row(pdf, "Net Energy Charge", f"Rs. {res['net_ec']:.2f}", is_bold=True)
        PDFGenerator._draw_row(pdf, "Electricity Duty", f"Rs. {res['duty']:.2f}")
        PDFGenerator._draw_row(pdf, "Fixed Charge", f"Rs. {res['fc']:.2f}")
        PDFGenerator._draw_row(pdf, "[A] TOTAL ACTUAL MONTHLY CHARGES", f"Rs. {res['shadow_bill']:.2f}", is_bold=True, fill=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "B. DAILY PREPAID DEDUCTIONS (ALREADY PAID)")
        PDFGenerator._draw_row(pdf, "Total Daily Energy Deducted", f"Rs. {res['daily_energy']:.2f}")
        PDFGenerator._draw_row(pdf, "Total Daily Fixed Deducted", f"Rs. {res['daily_fc']:.2f}")
        PDFGenerator._draw_row(pdf, "Total Daily Duty Deducted", f"Rs. {res['daily_duty']:.2f}")
        PDFGenerator._draw_row(pdf, "[B] TOTAL ALREADY DEDUCTED", f"Rs. {res['daily_deducted']:.2f}", is_bold=True, fill=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "C. TRUE-UP SETTLEMENT")
        pdf.set_font("Arial", "B", 10)
        pdf.set_fill_color(220, 220, 220)
        pdf.cell(70, 7, "  Component", border=1, fill=True)
        pdf.cell(40, 7, "Actual (A)  ", border=1, align="R", fill=True)
        pdf.cell(40, 7, "Deducted (B)  ", border=1, align="R", fill=True)
        pdf.cell(40, 7, "Difference  ", border=1, ln=True, align="R", fill=True)

        PDFGenerator._draw_row(pdf, "Energy Charge", f"{res['net_ec']:.2f}", f"{res['daily_energy']:.2f}", f"{(res['net_ec'] - res['daily_energy']):.2f}")
        PDFGenerator._draw_row(pdf, "Fixed Charge", f"{res['fc']:.2f}", f"{res['daily_fc']:.2f}", f"{(res['fc'] - res['daily_fc']):.2f}")
        PDFGenerator._draw_row(pdf, "Duty", f"{res['duty']:.2f}", f"{res['daily_duty']:.2f}", f"{(res['duty'] - res['daily_duty']):.2f}")

        diff = res["shadow_bill"] - res["daily_deducted"]
        pdf.set_font("Arial", "B", 11)
        adj_text = f"DEBIT of Rs. {diff:.2f}" if diff > 0 else f"CREDIT of Rs. {abs(diff):.2f}" if diff < 0 else "NIL"
        pdf.cell(190, 8, f"  Net True-Up Adjustment: {adj_text} applied to wallet.", border=1, ln=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "D. ARREAR & FINANCIAL LEDGER")
        PDFGenerator._draw_row(pdf, "Arrear Installments Recovered This Month:", f"Rs. {res.get('total_inst', 0):.2f}")
        PDFGenerator._draw_row(pdf, "Remaining Arrear Balance:", f"Rs. {consumer.arrear_balance:.2f}")
        PDFGenerator._draw_row(pdf, "Closing Wallet Balance:", f"Rs. {consumer.wallet_balance:.2f}", is_bold=True, fill=True)

        pdf.ln(8)
        pdf.set_font("Arial", "I", 8)
        pdf.cell(0, 5, "This is a system-generated settlement statement. Please maintain sufficient wallet balance availability.", ln=True, align="C")

        return PDFGenerator._get_clean_pdf_bytes(pdf)

    @staticmethod
    def generate_solar_settlement_bill(consumer: Any, res: Dict[str, Any]) -> bytes:
        if not HAS_FPDF:
            return b"FPDF not installed."
        pdf = FPDF()
        pdf.add_page()

        pdf.set_font("Arial", "B", 16)
        pdf.set_text_color(32, 74, 135)
        pdf.cell(0, 10, "VOLTENGINE DISCOM - SOLARNET 360", ln=True, align="C")
        pdf.set_font("Arial", "B", 12)
        pdf.cell(0, 8, "MONTHLY SOLAR NET-METERING SETTLEMENT", ln=True, align="C")
        pdf.set_text_color(0, 0, 0)
        pdf.ln(2)

        pdf.set_font("Arial", "", 10)
        pdf.cell(95, 7, f" Billing Period : {res['billing_period']}", border=1)
        pdf.cell(95, 7, f" Invoice Date : {datetime.now().strftime('%d-%m-%Y')}", border=1, ln=True)
        pdf.cell(95, 7, f" Consumer ID : {consumer.consumer_id}", border=1)
        pdf.cell(95, 7, f" Meter / Cap : {consumer.meter_number} | {consumer.solar_capacity_kw} kW", border=1, ln=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "A. NET-METERING ENERGY ACCOUNTING (REGULATORY LAYER 2)")
        PDFGenerator._draw_row(pdf, "Opening Carry-Forward Credit", f"{res['opening_carry_forward_credit_kwh']:.2f} kWh")
        PDFGenerator._draw_row(pdf, "Total Grid Import (Verified)", f"{res['total_import_kwh']:.2f} kWh")
        PDFGenerator._draw_row(pdf, "Total Grid Export (Verified)", f"{res['total_export_kwh']:.2f} kWh")
        PDFGenerator._draw_row(pdf, "Net Billed Units", f"{res['net_billed_units_kwh']:.2f} kWh", is_bold=True, fill=True)
        PDFGenerator._draw_row(pdf, "Closing Carry-Forward Credit", f"{res['closing_carry_forward_credit_kwh']:.2f} kWh", is_bold=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "B. REGULATORY CHARGES & RECONCILIATION")
        PDFGenerator._draw_row(pdf, "Gross Energy Charge (Net Units)", f"Rs. {res['gross_energy_charge']:.2f}")
        PDFGenerator._draw_row(pdf, "Less: Govt Subsidy", f"-Rs. {res['subsidy']:.2f}")
        PDFGenerator._draw_row(pdf, "Net Energy Charge", f"Rs. {res['net_energy_charge']:.2f}", is_bold=True)
        PDFGenerator._draw_row(pdf, "Fixed Charge", f"Rs. {res['fixed_charge']:.2f}")
        PDFGenerator._draw_row(pdf, "Demand Charge", f"Rs. {res['demand_charge']:.2f}")
        PDFGenerator._draw_row(pdf, "Electricity Duty", f"Rs. {res['electricity_duty']:.2f}")
        PDFGenerator._draw_row(pdf, "TOTAL REGULATORY BILL", f"Rs. {res['total_regulatory_bill']:.2f}", is_bold=True, fill=True)
        PDFGenerator._draw_row(pdf, "Provisional Daily Estimates (Sum)", f"Rs. {res['provisional_daily_estimated_total']:.2f}")
        PDFGenerator._draw_row(pdf, "Reconciliation Variance", f"Rs. {res['reconciliation_variance']:.2f}", is_bold=True)

        return PDFGenerator._get_clean_pdf_bytes(pdf)
