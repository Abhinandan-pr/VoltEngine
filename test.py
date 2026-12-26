import streamlit as st
import pandas as pd
from datetime import datetime, date
import calendar
import tempfile
import os
import math
from pathlib import Path

from models.solar import SolarConsumer
from billing.solar_daily import ACTIVE_READING_STATUSES, SolarDailyAccountingEngine
from billing.solar_monthly import SolarMonthlySettlementEngine

# Attempt to import FPDF for PDF Generation
try:
    from fpdf import FPDF
    HAS_FPDF = True
except ImportError:
    HAS_FPDF = False
    FPDF = None

# ==========================================
# 0. PDF GENERATOR UTILITY (FILE-BUFFER FIX)
# ==========================================
class PDFGenerator:
    @staticmethod
    def _draw_section_header(pdf, title):
        pdf.set_font("Arial", 'B', 11)
        pdf.set_fill_color(32, 74, 135) # Dark Blue
        pdf.set_text_color(255, 255, 255)
        pdf.cell(190, 8, f"  {title}", border=1, ln=True, fill=True)
        pdf.set_text_color(0, 0, 0)

    @staticmethod
    def _draw_row(pdf, col1, col2, col3="", col4="", is_bold=False, fill=False):
        pdf.set_font("Arial", 'B' if is_bold else '', 10)
        if fill: pdf.set_fill_color(240, 240, 240)
        
        if col3 == "" and col4 == "":
            pdf.cell(140, 7, f"  {col1}", border=1, fill=fill)
            pdf.cell(50, 7, f"{col2}  ", border=1, ln=True, align='R', fill=fill)
        else:
            pdf.cell(70, 7, f"  {col1}", border=1, fill=fill)
            pdf.cell(40, 7, f"{col2}  ", border=1, align='R', fill=fill)
            pdf.cell(40, 7, f"{col3}  ", border=1, align='R', fill=fill)
            pdf.cell(40, 7, f"{col4}  ", border=1, ln=True, align='R', fill=fill)

    @staticmethod
    def _get_clean_pdf_bytes(pdf):
        """Bulletproof method to extract PDF bytes without encoding corruption."""
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
            temp_path = tmp.name
            
        try:
            # Let FPDF write to a physical file natively
            try:
                pdf.output(temp_path)
            except Exception:
                pdf.output(name=temp_path, dest='F')
                
            # Read the clean binary data
            with open(temp_path, "rb") as f:
                pdf_bytes = f.read()
                
            return pdf_bytes
            
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    @staticmethod
    def generate_conversion_bill(consumer, details):
        if not HAS_FPDF: return b"FPDF not installed."
        pdf = FPDF()
        pdf.add_page()
        
        # --- HEADER ---
        pdf.set_font("Arial", 'B', 16)
        pdf.set_text_color(32, 74, 135)
        pdf.cell(0, 10, "VOLTENGINE DISCOM UTILITY", ln=True, align='C')
        pdf.set_font("Arial", 'B', 12)
        pdf.cell(0, 8, "NORMAL-TO-SMART CONVERSION BILL", ln=True, align='C')
        pdf.set_text_color(0, 0, 0)
        pdf.ln(5)
        
        # --- CONSUMER DETAILS ---
        pdf.set_font("Arial", '', 10)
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
        
        # --- SECTION A: UNBILLED PERIOD ---
        PDFGenerator._draw_section_header(pdf, "A. UNBILLED PERIOD CALCULATION (FLAT RATE)")
        PDFGenerator._draw_row(pdf, "Previous Billed Reading", details['prev_r'])
        PDFGenerator._draw_row(pdf, "Conversion Day Reading", details['mig_r'], fill=True)
        PDFGenerator._draw_row(pdf, "Units for Unbilled Period", details['units'], is_bold=True)
        
        pdf.set_font("Arial", 'B', 10)
        pdf.set_fill_color(220, 220, 220)
        pdf.cell(190, 7, "  Detail Breakdown:", border=1, ln=True, fill=True)
        
        for slab in details['slab_breakdown']:
            PDFGenerator._draw_row(pdf, f"   {slab['desc']}", f"Rs. {slab['charge']:.2f}")
            
        PDFGenerator._draw_row(pdf, "Gross Energy Charge:", f"Rs. {details['gross_ec']:.2f}", is_bold=True, fill=True)
        PDFGenerator._draw_row(pdf, "Less: Subsidy:", f"-Rs. {details['subsidy']:.2f}")
        PDFGenerator._draw_row(pdf, "Fixed Charges (Prorated):", f"Rs. {details['fc']:.2f}")
        PDFGenerator._draw_row(pdf, "Electricity Duty:", f"Rs. {details['duty']:.2f}")
        PDFGenerator._draw_row(pdf, "DPS (Delayed Payment Surcharge):", f"Rs. {details.get('dps', 0):.2f}")
        PDFGenerator._draw_row(pdf, "Total Unbilled Amount:", f"Rs. {details['total_unbilled']:.2f}", is_bold=True, fill=True)
        pdf.ln(5)

        # --- SECTION B: RECONCILIATION ---
        PDFGenerator._draw_section_header(pdf, "B. ACCOUNT RECONCILIATION")
        PDFGenerator._draw_row(pdf, "Old Arrear:", f"Rs. {details['old_arrear']:.2f}")
        PDFGenerator._draw_row(pdf, "Add: Unbilled Amount:", f"Rs. {details['total_unbilled']:.2f}")
        total_out = details['old_arrear'] + details['total_unbilled']
        PDFGenerator._draw_row(pdf, "Total Outstanding:", f"Rs. {total_out:.2f}", is_bold=True, fill=True)
        PDFGenerator._draw_row(pdf, "Less: Security Deposit:", f"-Rs. {details['sec_dep']:.2f}")
        
        # Highlighted final balances
        pdf.set_font("Arial", 'B', 11)
        pdf.set_fill_color(32, 74, 135)
        pdf.set_text_color(255, 255, 255)
        pdf.cell(140, 8, "  OPENING ARREAR (Prepaid):", border=1, fill=True)
        pdf.cell(50, 8, f"Rs. {consumer.arrear_balance:.2f}  ", border=1, ln=True, align='R', fill=True)
        pdf.cell(140, 8, "  OPENING WALLET BALANCE:", border=1, fill=True)
        pdf.cell(50, 8, f"Rs. {consumer.wallet_balance:.2f}  ", border=1, ln=True, align='R', fill=True)
        pdf.set_text_color(0, 0, 0)
        
        pdf.ln(5)
        pdf.set_font("Arial", 'B', 10)
        pdf.cell(190, 6, "Remarks:", ln=True)
        pdf.set_font("Arial", '', 10)
        pdf.cell(190, 6, f"   * Recovery Days: {details['rec_days']} Days", ln=True)
        pdf.cell(190, 6, f"   * Installment Per Day: Rs. {consumer.installment.get('daily', 0):.2f}", ln=True)

        return PDFGenerator._get_clean_pdf_bytes(pdf)

    @staticmethod
    def generate_settlement_bill(consumer, res):
        if not HAS_FPDF: return b"FPDF not installed."
        pdf = FPDF()
        pdf.add_page()
        
        # --- HEADER ---
        pdf.set_font("Arial", 'B', 16)
        pdf.set_text_color(32, 74, 135)
        pdf.cell(0, 10, "VOLTENGINE DISCOM", ln=True, align='C')
        pdf.set_font("Arial", 'B', 12)
        pdf.cell(0, 8, "MONTHLY PREPAID SETTLEMENT INVOICE", ln=True, align='C')
        pdf.set_text_color(0, 0, 0)
        pdf.ln(2)
        
        # Metadata table
        pdf.set_font("Arial", '', 10)
        pdf.cell(95, 7, f" Billing Month : {res['month']}", border=1)
        pdf.cell(95, 7, f" Invoice Date : {datetime.now().strftime('%d-%m-%Y')}", border=1, ln=True)
        pdf.cell(95, 7, f" Consumer ID : {consumer.consumer_id}", border=1)
        pdf.cell(95, 7, f" Category : {consumer.category_id} | Load: {consumer.load_kw}KW", border=1, ln=True)
        pdf.ln(5)

        # --- SECTION A: ACTUAL MONTHLY CHARGES ---
        PDFGenerator._draw_section_header(pdf, "A. ACTUAL MONTHLY CHARGES (SHADOW BILL)")
        PDFGenerator._draw_row(pdf, "Total Units (KWh)", f"{res['units']:.2f} KWh", is_bold=True, fill=True)
        
        # NEW: ToD Breakdown
        pdf.set_font("Arial", 'I', 9)
        PDFGenerator._draw_row(pdf, "   - Normal Slot (23:00 - 09:00)", f"{res.get('total_norm', 0):.2f} KWh")
        PDFGenerator._draw_row(pdf, "   - Off-Peak Slot (09:00 - 17:00)", f"{res.get('total_offpeak', 0):.2f} KWh")
        PDFGenerator._draw_row(pdf, "   - Peak Slot (17:00 - 23:00)", f"{res.get('total_peak', 0):.2f} KWh")
        pdf.set_font("Arial", '', 10)

        PDFGenerator._draw_row(pdf, "Gross Energy Charge (Inc. ToD)", f"Rs. {res['gross_ec']:.2f}")
        PDFGenerator._draw_row(pdf, "Less: Govt Subsidy", f"-Rs. {res['subsidy']:.2f}")
        PDFGenerator._draw_row(pdf, "Net Energy Charge", f"Rs. {res['net_ec']:.2f}", is_bold=True)
        PDFGenerator._draw_row(pdf, "Electricity Duty", f"Rs. {res['duty']:.2f}")
        PDFGenerator._draw_row(pdf, "Fixed Charge", f"Rs. {res['fc']:.2f}")
        PDFGenerator._draw_row(pdf, "[A] TOTAL ACTUAL MONTHLY CHARGES", f"Rs. {res['shadow_bill']:.2f}", is_bold=True, fill=True)
        pdf.ln(5)

        # --- SECTION B: DAILY DEDUCTIONS ---
        PDFGenerator._draw_section_header(pdf, "B. DAILY PREPAID DEDUCTIONS (ALREADY PAID)")
        PDFGenerator._draw_row(pdf, "Total Daily Energy Deducted", f"Rs. {res['daily_energy']:.2f}")
        PDFGenerator._draw_row(pdf, "Total Daily Fixed Deducted", f"Rs. {res['daily_fc']:.2f}")
        PDFGenerator._draw_row(pdf, "Total Daily Duty Deducted", f"Rs. {res['daily_duty']:.2f}")
        PDFGenerator._draw_row(pdf, "[B] TOTAL ALREADY DEDUCTED", f"Rs. {res['daily_deducted']:.2f}", is_bold=True, fill=True)
        pdf.ln(5)

        # --- SECTION C: TRUE-UP ---
        PDFGenerator._draw_section_header(pdf, "C. TRUE-UP SETTLEMENT")
        pdf.set_font("Arial", 'B', 10)
        pdf.set_fill_color(220, 220, 220)
        pdf.cell(70, 7, "  Component", border=1, fill=True)
        pdf.cell(40, 7, "Actual (A)  ", border=1, align='R', fill=True)
        pdf.cell(40, 7, "Deducted (B)  ", border=1, align='R', fill=True)
        pdf.cell(40, 7, "Difference  ", border=1, ln=True, align='R', fill=True)
        
        PDFGenerator._draw_row(pdf, "Energy Charge", f"{res['net_ec']:.2f}", f"{res['daily_energy']:.2f}", f"{(res['net_ec'] - res['daily_energy']):.2f}")
        PDFGenerator._draw_row(pdf, "Fixed Charge", f"{res['fc']:.2f}", f"{res['daily_fc']:.2f}", f"{(res['fc'] - res['daily_fc']):.2f}")
        PDFGenerator._draw_row(pdf, "Duty", f"{res['duty']:.2f}", f"{res['daily_duty']:.2f}", f"{(res['duty'] - res['daily_duty']):.2f}")
        
        diff = res['shadow_bill'] - res['daily_deducted']
        pdf.set_font("Arial", 'B', 11)
        adj_text = f"DEBIT of Rs. {diff:.2f}" if diff > 0 else f"CREDIT of Rs. {abs(diff):.2f}" if diff < 0 else "NIL"
        pdf.cell(190, 8, f"  Net True-Up Adjustment: {adj_text} applied to wallet.", border=1, ln=True)
        pdf.ln(5)

        # --- SECTION D: LEDGER & ARREARS ---
        PDFGenerator._draw_section_header(pdf, "D. ARREAR & FINANCIAL LEDGER")
        # NEW: Show the installments collected
        PDFGenerator._draw_row(pdf, "Arrear Installments Recovered This Month:", f"Rs. {res.get('total_inst', 0):.2f}")
        PDFGenerator._draw_row(pdf, "Remaining Arrear Balance:", f"Rs. {consumer.arrear_balance:.2f}")
        PDFGenerator._draw_row(pdf, "Closing Wallet Balance:", f"Rs. {consumer.wallet_balance:.2f}", is_bold=True, fill=True)
        
        pdf.ln(8)
        pdf.set_font("Arial", 'I', 8)
        pdf.cell(0, 5, "This is a system-generated settlement statement. Please maintain sufficient wallet balance availability.", ln=True, align='C')

        return PDFGenerator._get_clean_pdf_bytes(pdf)

    @staticmethod
    def generate_solar_settlement_bill(consumer, res):
        if not HAS_FPDF: return b"FPDF not installed."
        pdf = FPDF()
        pdf.add_page()

        pdf.set_font("Arial", 'B', 16)
        pdf.set_text_color(32, 74, 135)
        pdf.cell(0, 10, "VOLTENGINE DISCOM - SOLARNET 360", ln=True, align='C')
        pdf.set_font("Arial", 'B', 12)
        pdf.cell(0, 8, "MONTHLY SOLAR NET-METERING SETTLEMENT", ln=True, align='C')
        pdf.set_text_color(0, 0, 0)
        pdf.ln(2)

        pdf.set_font("Arial", '', 10)
        pdf.cell(95, 7, f" Billing Period : {res['billing_period']}", border=1)
        pdf.cell(95, 7, f" Invoice Date : {datetime.now().strftime('%d-%m-%Y')}", border=1, ln=True)
        pdf.cell(95, 7, f" Consumer ID : {consumer.consumer_id}", border=1)
        pdf.cell(95, 7, f" Meter / Cap : {consumer.meter_number} | {consumer.solar_capacity_kw} kW", border=1, ln=True)
        pdf.ln(5)

        PDFGenerator._draw_section_header(pdf, "A. NET-METERING ENERGY ACCOUNTING (BERC LAYER 2)")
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

# ==========================================
# 1. DATA MANAGER
# ==========================================
class DataManager:
    @staticmethod
    def init():
        if 'categories' not in st.session_state:
            st.session_state.categories = {
                "DS-II": {
                    "cat_id": "DS-II", "name": "Domestic Rural", "fixed_charge": 120.0,
                    "demand_rate": 250.0, "subsidy_rate": 1.00, "duty_rate": 0.05,
                    "tod_peak_surcharge": 0.10, # +10% 
                    "tod_offpeak_rebate": 0.20, # -20%
                    "slabs": [{"Upto KWh": 50, "Rate (₹)": 3.10}, {"Upto KWh": 100, "Rate (₹)": 3.60}, {"Upto KWh": 999999, "Rate (₹)": 4.10}]
                },
                "NDS-I": { 
                    "cat_id": "NDS-I", "name": "Non-Domestic Urban", "fixed_charge": 250.0,
                    "demand_rate": 400.0, "subsidy_rate": 0.00, "duty_rate": 0.08,
                    "tod_peak_surcharge": 0.20, # +20%
                    "tod_offpeak_rebate": 0.20, # -20%
                    "slabs": [{"Upto KWh": 100, "Rate (₹)": 5.50}, {"Upto KWh": 999999, "Rate (₹)": 6.50}]
                }
            }
        if 'consumers' not in st.session_state: st.session_state.consumers = {}
        if 'ledger' not in st.session_state: st.session_state.ledger = []
        if 'readings' not in st.session_state: st.session_state.readings = []
        if 'settlements' not in st.session_state: st.session_state.settlements = []
        if 'solar_consumers' not in st.session_state: st.session_state.solar_consumers = {}
        if 'solar_engine' not in st.session_state: st.session_state.solar_engine = SolarDailyAccountingEngine()
        if 'solar_settlements' not in st.session_state: st.session_state.solar_settlements = []

    @staticmethod
    def get_tariff(cat_id): return st.session_state.categories.get(cat_id)
    @staticmethod
    def save_consumer(consumer): st.session_state.consumers[consumer.consumer_id] = consumer
    @staticmethod
    def get_consumer(c_id): return st.session_state.consumers.get(c_id)
    @staticmethod
    def add_reading_log(data): st.session_state.readings.append(data)
    @staticmethod
    def add_ledger_entry(date, c_id, desc, amount, type_, balance):
        st.session_state.ledger.append({
            "Date": str(date), "Consumer ID": c_id, "Description": desc,
            "Amount (₹)": float(amount), "Type": type_, "Running Balance (₹)": float(balance),
            "Timestamp": datetime.now().strftime("%H:%M:%S")
        })

# ==========================================
# 2. CORE LOGIC & ENGINES
# ==========================================
class Consumer:
    def __init__(self, consumer_id, name, address, category_id, wallet, arrear, load, installment, initial_reading, billing_month):
        self.consumer_id = consumer_id
        self.name = name
        self.address = address
        self.category_id = category_id
        self.wallet_balance = float(wallet)
        self.arrear_balance = float(arrear)
        self.load_kw = float(load)
        self.installment = installment 
        self.last_reading = float(initial_reading)
        self.current_billing_month = billing_month 
        self.status = "ACTIVE"
        self.negative_days = 0 
        self.amendments = []

class PaymentEngine:
    @staticmethod
    def process_recharge(consumer, amount):
        amount = float(amount)
        if not math.isfinite(amount) or amount <= 0:
            raise ValueError("Recharge amount must be a positive finite number.")
        consumer.wallet_balance += amount
        remarks = "Wallet Recharge"
        if consumer.wallet_balance >= 0 and consumer.status == "DISCONNECTED":
            consumer.status = "ACTIVE"
            consumer.negative_days = 0
            remarks += " (Auto-Reconnected)"
            consumer.amendments.append({"Date": datetime.now().strftime("%Y-%m-%d"), "Type": "Status", "Details": "DISCONNECTED -> ACTIVE"})
        elif consumer.wallet_balance >= 0 and consumer.negative_days > 0:
            consumer.negative_days = 0
            remarks += " (Warning Reset)"
        DataManager.save_consumer(consumer)
        DataManager.add_ledger_entry(datetime.now().date(), consumer.consumer_id, remarks, amount, "CREDIT", consumer.wallet_balance)
        return consumer.wallet_balance

    @staticmethod
    def process_arrear_payment(consumer, amount, recovery_days):
        amount = float(amount)
        recovery_days = int(recovery_days)
        if not math.isfinite(amount) or amount <= 0:
            raise ValueError("Arrear payment must be a positive finite number.")
        if recovery_days <= 0:
            raise ValueError("Recovery period must be at least one day.")
        if consumer.arrear_balance <= 0:
            raise ValueError("There is no outstanding arrear to pay.")
        paid_amount = min(amount, consumer.arrear_balance)
        consumer.arrear_balance -= paid_amount
        if consumer.arrear_balance > 0:
            consumer.installment = {"daily": round(consumer.arrear_balance / recovery_days, 2), "recovery_days": recovery_days}
        else:
            consumer.installment = {"daily": 0.0, "recovery_days": 0}
        DataManager.save_consumer(consumer)
        DataManager.add_ledger_entry(datetime.now().date(), consumer.consumer_id, f"Arrear Payment Received", 0.0, "INFO", consumer.wallet_balance)
        return paid_amount

class SlabEngine:
    @staticmethod
    def calculate_energy_charge_with_breakdown(units, slabs):
        units = float(units)
        if not math.isfinite(units) or units < 0:
            raise ValueError("Units must be a non-negative finite number.")
        if not slabs:
            raise ValueError("At least one tariff slab is required.")
        sorted_slabs = sorted(slabs, key=lambda x: x['Upto KWh'])
        charge = 0.0
        remaining_units = units
        prev_limit = 0
        breakdown = []
        
        for slab in sorted_slabs:
            slab_size = slab['Upto KWh'] - prev_limit
            if remaining_units <= 0: break
            units_in_slab = min(remaining_units, slab_size)
            cost = units_in_slab * slab['Rate (₹)']
            charge += cost
            
            upper_label = "Above" if slab['Upto KWh'] > 90000 else f"{slab['Upto KWh']}"
            breakdown.append({
                "desc": f"{prev_limit+1}-{upper_label} Units @ Rs.{slab['Rate (₹)']}",
                "charge": cost
            })
            
            remaining_units -= units_in_slab
            prev_limit = slab['Upto KWh']
            
        return charge, breakdown

class MigrationEngine:
    @staticmethod
    def migrate(old_acc, name, address, category_id, old_arrear, security_dep, load, prev_r, mig_r, mig_date, recovery_days=365):
        if DataManager.get_consumer(f"PRE-{old_acc}"):
            raise ValueError(f"Consumer PRE-{old_acc} already exists.")
        values = {
            "Old arrears": old_arrear,
            "Security deposit": security_dep,
            "Load": load,
            "Previous reading": prev_r,
            "Migration reading": mig_r,
        }
        for label, value in values.items():
            if not math.isfinite(float(value)) or float(value) < 0:
                raise ValueError(f"{label} must be a non-negative finite number.")
        if float(mig_r) < float(prev_r):
            raise ValueError("Migration reading cannot be below the previous billed reading.")
        if int(recovery_days) <= 0:
            raise ValueError("Recovery period must be at least one day.")
        unbilled_units = max(0, mig_r - prev_r)
        tariff = DataManager.get_tariff(category_id)
        if not tariff:
            raise ValueError("Unknown tariff category.")
        
        # Legacy meters do NOT have ToD slots. The unbilled period is strictly flat-rate.
        gross_ec, slab_breakdown = SlabEngine.calculate_energy_charge_with_breakdown(unbilled_units, tariff['slabs'])
        subsidy = unbilled_units * tariff.get('subsidy_rate', 0.0)
        net_ec = max(0, gross_ec - subsidy)
        
        fc = tariff['fixed_charge']
        duty = (net_ec + fc) * tariff['duty_rate']
        
        total_unbilled = net_ec + fc + duty
        total_debt = float(old_arrear) + total_unbilled
        
        net_balance = total_debt - float(security_dep)
        new_wallet = abs(net_balance) if net_balance < 0 else 0.0
        new_arrear = net_balance if net_balance > 0 else 0.0
        inst_amt = round(new_arrear / recovery_days, 2) if new_arrear > 0 else 0
        
        start_month = mig_date.strftime("%Y-%m")
        c = Consumer(f"PRE-{old_acc}", name, address, category_id, new_wallet, new_arrear, load, {"daily": inst_amt, "recovery_days": recovery_days}, mig_r, start_month)
        
        DataManager.add_ledger_entry(mig_date, c.consumer_id, f"Legacy Unbilled Conv. ({unbilled_units} units - Flat Rate)", -total_unbilled, "INFO", new_wallet)
        if new_wallet > 0:
            DataManager.add_ledger_entry(mig_date, c.consumer_id, "Opening Balance (Sec Dep Adj)", new_wallet, "CREDIT", new_wallet)
        
        pdf_details = {
            "prev_r": prev_r, "mig_r": mig_r, "mig_date": str(mig_date), "units": unbilled_units,
            "slab_breakdown": slab_breakdown, "gross_ec": gross_ec, "subsidy": subsidy,
            "fc": fc, "duty": duty, "total_unbilled": total_unbilled, "old_arrear": old_arrear,
            "sec_dep": security_dep, "rec_days": recovery_days
        }
        
        return c, pdf_details


class MeterAssessmentEngine:
    """Bihar Supply Code 9.16 energy assessment for a non-functional meter."""
    @staticmethod
    def assess_defective_meter(history_units, history_months, outage_days,
                               previously_billed_units=0, check_meter_units=None,
                               monthly_minimum_units=0):
        vals = (history_units, outage_days, previously_billed_units,
                monthly_minimum_units)
        if any(not math.isfinite(float(v)) or float(v) < 0 for v in vals):
            raise ValueError("Meter assessment values must be non-negative and finite.")
        if history_months not in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12):
            raise ValueError("History period must be between 1 and 12 months.")
        if history_months < 12:
            basis = "Actual functional history (new consumer / under 12 months)"
        else:
            basis = "Average consumption over previous 12 months (Bihar Supply Code 9.16)"
        if check_meter_units is not None:
            if not math.isfinite(float(check_meter_units)) or float(check_meter_units) < 0:
                raise ValueError("Check-meter units must be non-negative and finite.")
            assessed = float(check_meter_units)
            basis = "Available check-meter reading"
        else:
            monthly_average = float(history_units) / history_months
            assessed = max(monthly_average * float(outage_days) / 30.0,
                           float(monthly_minimum_units) * float(outage_days) / 30.0)
        adjustment = assessed - float(previously_billed_units)
        return {
            "basis": basis, "assessed_units": round(assessed, 2),
            "previously_billed_units": float(previously_billed_units),
            "adjustment_units": round(adjustment, 2),
            "monthly_average": round(float(history_units) / history_months, 2)
        }


class LFDHEngine:
    """Annexure 7 unauthorized-use assessment; never a defective-meter fallback."""
    FACTORS = {"Domestic power": 0.30, "Agriculture": 0.30,
               "Non-domestic": 0.50, "LT industrial": 0.50,
               "High tension": 0.75, "Other listed category": 0.50}

    @staticmethod
    def assess(load_kw, factor, days, hours_per_day):
        if any(not math.isfinite(float(v)) or float(v) < 0
               for v in (load_kw, factor, days, hours_per_day)):
            raise ValueError("LFDH inputs must be non-negative and finite.")
        return round(float(load_kw) * float(factor) * float(days) *
                     float(hours_per_day), 2)


class DPSEngine:
    """Estimate DPS on one unpaid bill principal under Bihar FY 2026-27 rules."""
    @staticmethod
    def calculate(principal, due_date, as_of_date, rate=0.015, grace_days=10):
        if not math.isfinite(float(principal)) or float(principal) < 0:
            raise ValueError("Outstanding bill principal must be non-negative and finite.")
        elapsed_days = (as_of_date - due_date).days
        if elapsed_days <= grace_days:
            return {"months": 0, "dps": 0.0}
        # 10-day grace applies, while any DPS due is reckoned from the bill's due date.
        months = math.ceil(elapsed_days / 30)
        return {"months": months, "dps": round(float(principal) * float(rate) * months, 2)}


class DemandAssessmentEngine:
    """Demand billing rule for tariff categories billed on recorded maximum demand."""
    @staticmethod
    def billing_demand(recorded_md_kw, contract_demand_kw):
        if any(not math.isfinite(float(v)) or float(v) < 0
               for v in (recorded_md_kw, contract_demand_kw)):
            raise ValueError("Demand values must be non-negative and finite.")
        floor = 0.75 * float(contract_demand_kw)
        return {"billing_demand_kw": max(float(recorded_md_kw), floor),
                "75pct_floor_kw": floor}

class PrepaidDailyBilling:
    def run(self, consumer, units_normal, units_offpeak, units_peak, max_demand, date_val, is_meter_change=False, is_non_com=False):
        for label, value in (("Normal units", units_normal), ("Off-peak units", units_offpeak),
                             ("Peak units", units_peak), ("Maximum demand", max_demand)):
            if not math.isfinite(float(value)) or float(value) < 0:
                return {"error": f"{label} must be a non-negative finite number."}
        units_normal, units_offpeak, units_peak, max_demand = map(
            float, (units_normal, units_offpeak, units_peak, max_demand)
        )
        tariff = DataManager.get_tariff(consumer.category_id)
        if not tariff: return {"error": "Invalid Tariff Category"}

        date_str = str(date_val)
        dt = datetime.strptime(date_str, "%Y-%m-%d") if isinstance(date_val, str) else date_val
        read_month = dt.strftime("%Y-%m")
        
        if read_month < consumer.current_billing_month:
            return {"error": f"Locked: Cannot post readings to {read_month}. Month is already settled."}

        remarks = []
        days_in_month = calendar.monthrange(dt.year, dt.month)[1]
        
        if is_non_com:
            units_consumed, gross_ec, subsidy, net_ec, penalty, tod_adj = 0, 0.0, 0.0, 0.0, 0.0, 0.0
            fc = tariff['fixed_charge'] / days_in_month
            duty = fc * tariff['duty_rate']
            remarks.append("Non-Com (Fixed Charge Only)")
        else:
            units_consumed = units_normal + units_offpeak + units_peak
            if units_consumed < 0: return {"error": "Negative Consumption. Check reading."}
            
            gross_ec, _ = SlabEngine.calculate_energy_charge_with_breakdown(units_consumed, tariff['slabs'])
            
            # --- TOD CALCULATION ---
            base_rate = min(tariff['slabs'], key=lambda x: x['Rate (₹)'])['Rate (₹)']
            tod_rebate_amt = units_offpeak * base_rate * tariff.get('tod_offpeak_rebate', 0.20)
            tod_surcharge_amt = units_peak * base_rate * tariff.get('tod_peak_surcharge', 0.10)
            tod_adj = tod_surcharge_amt - tod_rebate_amt
            
            gross_ec += tod_adj
            if tod_adj > 0: remarks.append(f"ToD Surcharge: +₹{tod_adj:.2f}")
            elif tod_adj < 0: remarks.append(f"ToD Rebate: -₹{abs(tod_adj):.2f}")

            subsidy = units_consumed * tariff.get('subsidy_rate', 0.0)
            net_ec = max(0, gross_ec - subsidy)
            
            fc = tariff['fixed_charge'] / days_in_month
            duty = (net_ec + fc) * tariff['duty_rate']
            
            penalty = 0.0
            if max_demand > consumer.load_kw:
                excess = max_demand - consumer.load_kw
                penalty = excess * tariff['demand_rate'] * 1.5 / days_in_month
                remarks.append(f"Excess Load (+{excess}KW)")

        inst = 0.0
        if consumer.arrear_balance > 0:
            inst = min(consumer.installment.get('daily', 0), consumer.arrear_balance)
            if inst == consumer.arrear_balance: remarks.append("Arrear Cleared!")

        total_deduction = net_ec + fc + duty + penalty + inst
        
        consumer.wallet_balance -= total_deduction
        consumer.arrear_balance -= inst
        if not is_meter_change: 
            consumer.last_reading += units_consumed
        
        # D&R Logic
        if consumer.wallet_balance < 0:
            consumer.negative_days += 1
            if consumer.negative_days == 1: remarks.append("SMS: 1st Negative Alert")
            elif consumer.negative_days == 2: remarks.append("SMS: 2nd Negative Alert")
            elif consumer.negative_days == 3: remarks.append("SMS: Pre-Disconnection Notice")
            elif consumer.negative_days == 4:
                consumer.status = "DISCONNECTED"
                remarks.append("ACTION: Power Disconnected")
                consumer.amendments.append({"Date": date_str, "Type": "Status", "Details": "ACTIVE -> DISCONNECTED"})
        
        desc = "Daily DCC Bill (with ToD)" if not is_meter_change else "Meter Changeout Final Bill"
        DataManager.add_ledger_entry(date_str, consumer.consumer_id, desc, -total_deduction, "DEBIT", consumer.wallet_balance)
        
        log_entry = {
            "Date": date_str, 
            "Consumer ID": consumer.consumer_id, 
            "Norm (U)": units_normal,       
            "Off-Pk (U)": units_offpeak,    
            "Peak (U)": units_peak,         
            "Total Units": units_consumed, 
            "Base EC": round(gross_ec - tod_adj, 2), 
            "ToD Adj": round(tod_adj, 2),            
            "Net EC": round(net_ec, 2), 
            "FC": round(fc, 2), 
            "Duty": round(duty, 2), 
            "Excess MD": round(penalty, 2), 
            "Inst": round(inst, 2),
            "Total Deducted": round(total_deduction, 2), 
            "Wallet": round(consumer.wallet_balance, 2),
            "Remarks": ", ".join(remarks) if remarks else "-"
        }
        DataManager.add_reading_log(log_entry)
        DataManager.save_consumer(consumer)
        return log_entry

class MonthlySettlementEngine:
    @staticmethod
    def run_settlement(consumer):
        month_str = consumer.current_billing_month
        
        if any(s['month'] == month_str and s['consumer_id'] == consumer.consumer_id for s in st.session_state.settlements):
            return {"status": "FAILED", "reason": f"Settlement for {month_str} already posted."}

        tariff = DataManager.get_tariff(consumer.category_id)
        logs = [l for l in st.session_state.readings if l['Consumer ID'] == consumer.consumer_id and month_str in str(l['Date'])]
        
        total_units = sum(l['Total Units'] for l in logs) if logs else 0
        total_norm = sum(l['Norm (U)'] for l in logs) if logs else 0
        total_offpeak = sum(l['Off-Pk (U)'] for l in logs) if logs else 0
        total_peak = sum(l['Peak (U)'] for l in logs) if logs else 0
        
        total_tod_adj = sum(l['ToD Adj'] for l in logs) if logs else 0
        total_inst = sum(l['Inst'] for l in logs) if logs else 0
        
        gross_ec, _ = SlabEngine.calculate_energy_charge_with_breakdown(total_units, tariff['slabs'])
        gross_ec += total_tod_adj
        
        total_subsidy = total_units * tariff.get('subsidy_rate', 0.0)
        net_ec = max(0, gross_ec - total_subsidy)
        
        fixed_charge = tariff['fixed_charge']
        duty = (net_ec + fixed_charge) * tariff['duty_rate']
        
        shadow_bill = net_ec + fixed_charge + duty
        
        daily_energy = sum(l['Net EC'] for l in logs) if logs else 0
        daily_fc = sum(l['FC'] for l in logs) if logs else 0
        daily_duty = sum(l['Duty'] for l in logs) if logs else 0
        daily_deducted = daily_energy + daily_fc + daily_duty
        
        adjustment = shadow_bill - daily_deducted
        
        status = "SUCCESS"
        if adjustment != 0:
            consumer.wallet_balance -= adjustment
            status = "SUCCESS" if consumer.wallet_balance >= 0 else "DEFICIT"
            type_ = "DEBIT" if adjustment > 0 else "CREDIT"
            DataManager.add_ledger_entry(datetime.now().strftime("%Y-%m-%d"), consumer.consumer_id, 
                                         f"Monthly True-Up Adj ({month_str})", -adjustment, type_, consumer.wallet_balance)

        invoice_desc = f"📜 INVOICE POSTED: {month_str} | Units: {total_units} | Total Bill: ₹{round(shadow_bill,2)}"
        DataManager.add_ledger_entry(datetime.now().strftime("%Y-%m-%d"), consumer.consumer_id, invoice_desc, 0.0, "INVOICE", consumer.wallet_balance)

        y, m = map(int, month_str.split('-'))
        m = 1 if m == 12 else m + 1
        y = y + 1 if m == 1 else y
        consumer.current_billing_month = f"{y:04d}-{m:02d}"

        DataManager.save_consumer(consumer)
        
        res = {
            "month": month_str, "consumer_id": consumer.consumer_id, "units": total_units,
            "total_norm": total_norm, "total_offpeak": total_offpeak, "total_peak": total_peak,
            "gross_ec": gross_ec, "subsidy": total_subsidy, "net_ec": net_ec, "fc": fixed_charge, "duty": duty,
            "shadow_bill": shadow_bill, 
            "daily_energy": daily_energy, "daily_fc": daily_fc, "daily_duty": daily_duty, "daily_deducted": daily_deducted,
            "total_inst": total_inst,
            "adjustment": adjustment, "status": status, "next_billing_month": consumer.current_billing_month
        }
        st.session_state.settlements.append(res)
        return res

# ==========================================
# 3. STREAMLIT UI & GUIDE MODAL
# ==========================================
st.set_page_config(page_title="VoltEngine Pro", layout="wide", page_icon="⚡")
DataManager.init()

@st.dialog("📖 VoltEngine Quick Start Guide")
def show_guide():
    st.markdown("""
    ### **Welcome to the VoltEngine Simulator!**
    This tool allows you to simulate the complete financial lifecycle of a Smart Prepaid Utility Consumer.
    
    **Follow these 4 steps to test the engine:**
    
    **1. 🔄 Normal-to-Smart Conversion**
    * Go to the **Normal-to-Smart Conversion** tab.
    * Convert a legacy user to prepaid by calculating their unbilled units (flat-rate) and adjusting their security deposit. 
    
    **2. 📟 Meter assessment and daily readings**
    * Go to the **Readings** tab.
    * Simulate smart meter daily pushes using the new ToD slots (Normal, Off-Peak, Peak).
    
    **3. 💰 Finance & Ledger**
    * Check the **DCC & Ledger** tab to audit the financial tracking and ToD breakdowns.
    * Go to **Finance** to process a recharge if the wallet drops below zero and triggers a Disconnection.
    
    **4. 📅 Monthly Settlement (True-Up)**
    * Go to the **Settlement** tab to close the billing month. 
    * The engine will reconcile daily low-slab deductions against the actual monthly telescopic slab cost.
    """)

if 'guide_shown' not in st.session_state:
    st.session_state.guide_shown = True
    show_guide()

st.sidebar.title("⚡ VoltEngine Menu")
active_consumers = list(st.session_state.consumers.keys())
selected_c_id = st.sidebar.selectbox("Active Consumer", ["Select"] + active_consumers)
st.sidebar.divider()

if st.sidebar.button("📖 Open Quick Start Guide", use_container_width=True):
    show_guide()

if not HAS_FPDF:
    st.sidebar.warning("⚠️ FPDF library missing. PDF downloads will not work. Run `pip install fpdf2` in your terminal.")

st.title("⚡ VoltEngine: Prepaid Billing  Simulator")

tabs = st.tabs(["⚙️ Masters", "🔄 Normal-to-Smart Conversion", "👤 Profile", "🛠️ Services", "📟 Readings", "📊 DCC & Ledger", "💰 Finance", "📅 Settlement", "📘 API Guide", "☀️ SolarNet 360"])

# --- TAB 1: CATEGORY ---
with tabs[0]:
    st.write("Active Tariff Categories")
    for key, val in st.session_state.categories.items():
        with st.expander(f"{val['name']} ({key})"): st.json(val)

# --- TAB 2: NORMAL-TO-SMART CONVERSION ---
with tabs[1]:
    st.caption("Normal-to-Smart conversion closes the old normal-meter account and opens smart-prepaid service.")
    c1, c2, c3, c4 = st.columns(4)
    acc = c1.text_input("Old Acc", "KNO-001")
    cat = c1.selectbox("Category", list(st.session_state.categories.keys()))
    arr = c2.number_input("Other old arrears (excluding the bill below)", min_value=0.0, value=0.0)
    sec = c2.number_input("Security Dep", 1000.0)
    ld = c3.number_input("Load (KW)", 2.0)
    mig_date = c3.date_input("Conversion Date")
    prev_r = c4.number_input("Prev Billed Reading", value=400.0)
    curr_r = c4.number_input("Reading on Conversion Day", value=450.0)
    with st.expander("Calculate DPS on an unpaid previous bill"):
        dps_col1, dps_col2 = st.columns(2)
        dps_principal = dps_col1.number_input("Outstanding bill principal (₹; excludes DPS)", min_value=0.0, value=3000.0)
        prior_due_date = dps_col1.date_input("Previous bill due date")
        dps_col2.info(f"DPS calculated through conversion date: {mig_date}")
        dps_result = DPSEngine.calculate(dps_principal, prior_due_date, mig_date)
        st.metric("Estimated DPS at 1.5% per month", f"₹{dps_result['dps']:.2f}")
        st.caption("After the 10-day grace, the FY 2026–27 Bihar tariff charges 1.5% per month on unpaid bill principal, reckoned from the printed due date. This single-bill estimate excludes DPS arrears and partial-payment allocation; use each bill's outstanding principal and due date separately for multiple bills. [BERC FY 2026–27 tariff order, DPS clause](https://berc.co.in/images/pdf/tariff-order/2026-27/DISCOMs_FO_TARIFF_CN_50_51_DT_180326.pdf)")
    
    # NEW: Error handling for backwards readings
    if prev_r > curr_r:
        st.error("⚠️ Previous Billed Reading cannot be greater than the Conversion Day Reading!")
    else:
        if st.button("Convert to Smart Prepaid"):
            try:
                c, pdf_details = MigrationEngine.migrate(acc, "John Doe", "Patna, Bihar", cat, arr + dps_principal + dps_result["dps"], sec, ld, prev_r, curr_r, mig_date)
                pdf_details["dps"] = dps_result["dps"]
                DataManager.save_consumer(c)
                st.success(f"Converted: {c.consumer_id}")
                st.session_state[f"pdf_{c.consumer_id}_mig"] = PDFGenerator.generate_conversion_bill(c, pdf_details)
            except (ValueError, TypeError) as exc:
                st.error(str(exc))

    if f"pdf_PRE-{acc}_mig" in st.session_state and isinstance(st.session_state[f"pdf_PRE-{acc}_mig"], bytes):
        st.download_button("⬇️ Download Final Conversion Bill PDF", data=st.session_state[f"pdf_PRE-{acc}_mig"], 
                           file_name=f"Conversion_Bill_{acc}.pdf", mime="application/pdf")

# --- TAB 3: PROFILE ---
with tabs[2]:
    if selected_c_id != "Select":
        c = DataManager.get_consumer(selected_c_id)
        st.header("Consumer Profile")
        colA, colB, colC, colD = st.columns(4)
        colA.markdown(f"**Category:** {c.category_id}")
        colA.markdown(f"**Load:** {c.load_kw} KW")
        colB.metric("Wallet", f"₹{c.wallet_balance:.2f}")
        colB.metric("Arrear", f"₹{c.arrear_balance:.2f}")
        
        status_color = "green" if c.status == "ACTIVE" else "red"
        colC.markdown(f"**Status:** :{status_color}[{c.status}]")
        colC.markdown(f"**Active Month:** {c.current_billing_month}")
        colD.info(f"Installment: ₹{c.installment.get('daily', 0)}/day ({c.installment.get('recovery_days', 0)} days left)")
        
        if c.amendments:
            st.subheader("📝 Amendment History")
            st.dataframe(pd.DataFrame(c.amendments), width="stretch")

# --- TAB 4: SERVICES ---
with tabs[3]:
    if selected_c_id != "Select":
        c = DataManager.get_consumer(selected_c_id)
        st.header("Service Requests (Amendments)")
        col1, col2 = st.columns(2)
        with col1:
            st.subheader("1. Master Data Change")
            new_load = st.number_input("New Load (KW)", value=c.load_kw)
            new_cat = st.selectbox("New Category", list(st.session_state.categories.keys()), index=list(st.session_state.categories.keys()).index(c.category_id))
            if st.button("Apply Master Data Change"):
                if new_load != c.load_kw or new_cat != c.category_id:
                    c.amendments.append({"Date": datetime.now().strftime("%Y-%m-%d %H:%M"), "Type": "Master Data", "Details": f"{c.load_kw}KW/{c.category_id} -> {new_load}KW/{new_cat}"})
                    c.load_kw, c.category_id = new_load, new_cat
                    DataManager.save_consumer(c)
                    st.success("Updated!")
        with col2:
            st.subheader("2. Meter Replacement (MCO)")
            st.info("Ensure you process the final MCO DCC before applying a new meter.")

        st.divider()
        st.subheader("Defective meter energy assessment")
        st.caption("For Bihar, Supply Code 9.16 uses the previous 12 months' average for an established consumer. For a new consumer with less than 12 months, use the actual period the meter worked. A check meter can be used when available. Enter units already billed during the outage so the result is an adjustment rather than a duplicate charge. [BERC Supply Code, clause 9.16](https://berc.co.in/images/pdf/Consolidated-Regl/supply-code-with-amend.pdf)")
        with st.form("defective_meter_assessment"):
            a1, a2, a3 = st.columns(3)
            meter_event = a1.selectbox("Meter event", ["Defective", "Damaged", "Burnt", "Stolen"])
            history_months = a1.selectbox("Available history (months)", list(range(1, 13)), index=11)
            history_units = a1.number_input("Units in selected history", min_value=0.0, value=0.0)
            out_of_order_date = a2.date_input("Meter out-of-order date")
            replacement_date = a2.date_input("Meter replacement / assessment end date")
            billed_units = a2.number_input("Units already billed for this period", min_value=0.0, value=0.0)
            minimum_units = a3.number_input("Tariff minimum units per month (if applicable)", min_value=0.0, value=0.0)
            check_units = a3.number_input("Check-meter units (0 = unavailable)", min_value=0.0, value=0.0)
            run_assessment = st.form_submit_button("Calculate meter assessment")
        if run_assessment:
            try:
                outage_days = (replacement_date - out_of_order_date).days
                if outage_days <= 0:
                    raise ValueError("Replacement / assessment end date must be after the out-of-order date.")
                result = MeterAssessmentEngine.assess_defective_meter(
                    history_units, history_months, outage_days, billed_units,
                    check_units if check_units > 0 else None, minimum_units)
                st.success(f"{meter_event} meter | {outage_days} days | Basis: {result['basis']}")
                st.metric("Average monthly history", f"{result['monthly_average']:.2f} units")
                st.metric("Assessed units for outage", f"{result['assessed_units']:.2f} units")
                st.metric("Adjustment after prior provisional billing", f"{result['adjustment_units']:+.2f} units")
                if history_months < 12:
                    st.info("Less than 12 months selected: this is the new-consumer/functional-history path. Confirm meter commissioning history and the utility's application before posting.")
            except ValueError as exc:
                st.error(str(exc))

        with st.expander("Defective MDI / maximum-demand assessment"):
            st.caption("For Bihar demand-based tariffs, the FY 2026–27 tariff bills the higher of recorded maximum demand and 75% of contract demand. This is a billing-demand floor, not an estimate of missing energy consumption. [BERC FY 2026–27 tariff order](https://berc.co.in/images/pdf/tariff-order/2026-27/DISCOMs_FO_TARIFF_CN_50_51_DT_180326.pdf)")
            mdi1, mdi2 = st.columns(2)
            recorded_md = mdi1.number_input("Recorded maximum demand (kW; enter 0 if unavailable)", min_value=0.0, value=0.0)
            contract_demand = mdi2.number_input("Contract demand (kW)", min_value=0.0, value=c.load_kw)
            if st.button("Calculate billing demand"):
                try:
                    demand = DemandAssessmentEngine.billing_demand(recorded_md, contract_demand)
                    st.metric("Billing demand", f"{demand['billing_demand_kw']:.2f} kW")
                    st.caption(f"75% contract-demand floor: {demand['75pct_floor_kw']:.2f} kW. Confirm that this consumer is on a demand-based tariff before posting.")
                except ValueError as exc:
                    st.error(str(exc))

        with st.expander("LFDH assessment — unauthorized use only"):
            st.warning("Do not use LFDH for an ordinary defective or replaced meter. Bihar Annexure 7 uses it for assessment of unauthorized use; this calculator reports assessed units only. It uses L × F × D × H, 12 months maximum only when the period cannot be ascertained, and requires a reasoned assessment order.")
            l1, l2 = st.columns(2)
            lfdh_load = l1.number_input("Connected load L (kW)", min_value=0.0, value=2.0)
            lfdh_category = l1.selectbox("Assessment category", list(LFDHEngine.FACTORS.keys()))
            lfdh_days = l2.number_input("Days D (max 12 months if not ascertainable)", min_value=0, max_value=365, value=30)
            lfdh_hours = l2.number_input("Average feeder supply hours/day H", min_value=0.0, max_value=24.0, value=12.0)
            if st.button("Calculate LFDH units"):
                assessed = LFDHEngine.assess(lfdh_load, LFDHEngine.FACTORS[lfdh_category], lfdh_days, lfdh_hours)
                st.metric("Assessed units (L × F × D × H)", f"{assessed:.2f} kWh")
                st.caption("The applicable assessment tariff and procedure must be applied separately by authorized utility staff.")

# --- TAB 5: READINGS ---
with tabs[4]:
    if selected_c_id != "Select":
        c = DataManager.get_consumer(selected_c_id)
        st.info(f"Active billing month: **{c.current_billing_month}** | Last Billed Reading: **{c.last_reading}**")
        
        is_non_com = st.checkbox("⚠️ Mark as Non-Communicating (Non-Com)")
        
        col1, col2 = st.columns(2)
        r_date = col1.date_input("Date")
        max_md = col1.number_input("Max Demand (KW)", value=c.load_kw)
        
        if is_non_com:
            st.warning("Meter is marked Non-Com. Only Fixed Charge & Installments will be billed.")
            u_normal, u_offpeak, u_peak = 0.0, 0.0, 0.0
        else:
            st.markdown("### ToD Interval Data")
            colA, colB, colC = st.columns(3)
            u_normal = colA.number_input("Normal Units (23:00 - 09:00)", value=3.0, step=0.1)
            u_offpeak = colB.number_input("Off-Peak Units (09:00 - 17:00)", value=4.0, step=0.1, help="-20% Rebate applied")
            u_peak = colC.number_input("Peak Units (17:00 - 23:00)", value=3.0, step=0.1, help="Surcharge applied (+10% DS, +20% NDS)")
            
            st.caption(f"*Simulated Next Reading will be: {c.last_reading + u_normal + u_offpeak + u_peak:.2f}*")
        
        if st.button("Run Daily DCC"):
            res = PrepaidDailyBilling().run(c, u_normal, u_offpeak, u_peak, max_md, r_date, is_non_com=is_non_com)
            if "error" not in res: 
                st.success(f"DCC Processed! Total Units: {u_normal + u_offpeak + u_peak}")
            else: 
                st.error(res["error"])

# --- TAB 6: DCC & LEDGER ---
with tabs[5]:
    if selected_c_id != "Select":
        dcc_tab, ledger_tab = st.tabs(["📊 DCC View (ToD Breakdown)", "📒 Ledger"])
        
        with dcc_tab:
            c_logs = [l for l in st.session_state.readings if l['Consumer ID'] == selected_c_id]
            if c_logs: 
                df_logs = pd.DataFrame(c_logs)
                
                # NEW: Dark-mode safe color highlighting
                def highlight_tod(s):
                    return ['background-color: #d4edda; color: black;' if s.name == 'Off-Pk (U)' 
                            else 'background-color: #f8d7da; color: black;' if s.name == 'Peak (U)' 
                            else 'background-color: #e2e3e5; color: black;' if s.name == 'Norm (U)' 
                            else '' for v in s]

                st.dataframe(df_logs.style.apply(highlight_tod), width="stretch")
            else:
                st.info("No daily DCC logs generated yet. Run a reading in the Readings tab.")
                
        with ledger_tab:
            c_ledg = [l for l in st.session_state.ledger if l['Consumer ID'] == selected_c_id]
            if c_ledg:
                df_ledg = pd.DataFrame(c_ledg)
                def color_type(val):
                    color = 'green' if val == 'CREDIT' else 'red' if val == 'DEBIT' else 'blue' if val == 'INVOICE' else 'gray'
                    return f'color: {color}'
                st.dataframe(df_ledg.style.map(color_type, subset=['Type']), width="stretch")
            else:
                st.info("No financial transactions yet.")

# --- TAB 7: FINANCE ---
with tabs[6]:
    if selected_c_id != "Select":
        c = DataManager.get_consumer(selected_c_id)
        pay_type = st.radio("Payment Type", ["Wallet Recharge", "Arrear Clearance"])
        if pay_type == "Wallet Recharge":
            w_amt = st.number_input("Recharge Amount (₹)", min_value=0.0, value=500.0)
            if st.button("Process Recharge"):
                try:
                    PaymentEngine.process_recharge(c, w_amt)
                    st.success("Recharged!")
                except ValueError as exc:
                    st.error(str(exc))
        elif pay_type == "Arrear Clearance":
            a_amt = st.number_input("Payment Amount (₹)", min_value=0.0, max_value=max(0.0, c.arrear_balance), value=min(1000.0, max(0.0, c.arrear_balance)))
            rec_days = st.slider("New Recovery Period (Days)", 30, 730, 365)
            if st.button("Process Arrear Payment"):
                try:
                    PaymentEngine.process_arrear_payment(c, a_amt, rec_days)
                    st.success("Arrear Processed.")
                except ValueError as exc:
                    st.error(str(exc))

# --- TAB 8: SETTLEMENT ---
with tabs[7]:
    if selected_c_id != "Select":
        c = DataManager.get_consumer(selected_c_id)
        st.header("Monthly Settlement & Invoice Generator")
        
        st.info(f"Ready to invoice for active month: **{c.current_billing_month}**")
        
        if st.button(f"Generate Invoice for {c.current_billing_month}"):
            res = MonthlySettlementEngine.run_settlement(c)
            if res.get("status") == "FAILED":
                st.error(res["reason"])
            else:
                st.success("Invoice Generated!")
                st.json(res)
                
                st.session_state[f"pdf_{c.consumer_id}_inv_{res['month']}"] = PDFGenerator.generate_settlement_bill(c, res)

        settled_months = [s['month'] for s in st.session_state.settlements if s['consumer_id'] == selected_c_id]
        for m in settled_months:
            key = f"pdf_{c.consumer_id}_inv_{m}"
            if key in st.session_state and isinstance(st.session_state[key], bytes):
                st.download_button(f"⬇️ Download Invoice PDF ({m})", data=st.session_state[key], 
                                   file_name=f"Invoice_{selected_c_id}_{m}.pdf", mime="application/pdf")

# --- TAB 9: HTTP API GUIDE ---
with tabs[8]:
    st.header("VoltEngine Billing API Guide")
    st.write("This guide explains how another app can call VoltEngine to calculate bills and recharge a wallet.")

    api_pdf = Path(__file__).parent / "output" / "pdf" / "VoltEngine_API_Guide.pdf"
    if api_pdf.is_file():
        st.download_button(
            "⬇️ Download the API Guide (PDF)",
            data=api_pdf.read_bytes(),
            file_name="VoltEngine_API_Guide.pdf",
            mime="application/pdf",
            key="download_api_guide",
        )
    else:
        st.info("The downloadable guide PDF is not installed. See the API setup below or run docs/build_api_guide.py to create it.")

    st.subheader("How a billing request works")
    flow_cols = st.columns(4)
    for col, step in zip(flow_cols, [
        "1. Your system sends account, meter, and tariff data.",
        "2. VoltEngine checks the API key and client IP.",
        "3. The billing engine calculates charges and ledger lines.",
        "4. Your system saves the returned balances and ledger.",
    ]):
        col.info(step)

    st.warning("VoltEngine is stateless: it does not save consumer records or wallet balances. Your system must save the returned state and send the latest balances with the next request.")

    st.subheader("1. Install and start the API service")
    st.code(
        'python -m pip install -e ".[api]"\n'
        '$env:VOLTENGINE_API_KEYS = "replace-with-a-long-random-key"\n'
        '$env:VOLTENGINE_ALLOWED_IPS = "203.0.113.10,198.51.100.0/24"\n'
        'python -m uvicorn http_api:app --host 0.0.0.0 --port 8000',
        language="powershell",
    )
    st.caption("Configure both environment variables on the API server. Replace sample keys and IPs with real approved values. Never commit API keys to source control.")

    st.subheader("2. Understand the two allowlists")
    st.markdown(
        "- **API key:** send an approved key in the `X-API-Key` request header.\n"
        "- **Client IP:** the request must originate from an approved IP address or CIDR range, such as `198.51.100.0/24`.\n"
        "- Both checks must pass. If either allowlist is missing, billing endpoints return `503` and stay disabled.\n"
        "- Behind a reverse proxy, configure trusted forwarded addresses only for that proxy. Do not trust arbitrary `X-Forwarded-For` values."
    )

    st.subheader("3. Available endpoints")
    st.dataframe(pd.DataFrame([
        {"Method": "GET", "Path": "/health", "Purpose": "Public service health check"},
        {"Method": "POST", "Path": "/v1/billing/daily", "Purpose": "Calculate a daily prepaid bill"},
        {"Method": "POST", "Path": "/v1/billing/monthly", "Purpose": "Summarize monthly ledger entries"},
        {"Method": "POST", "Path": "/v1/billing/recharge", "Purpose": "Add wallet funds"},
    ]), hide_index=True, use_container_width=True)
    st.caption("All /v1/billing endpoints require both allowlists. Open /docs on the running API server for interactive request forms.")

    st.subheader("Daily billing request")
    st.write("Send JSON to `POST /v1/billing/daily`. The final tariff slab must have `upto: null` so every unit can be priced.")
    st.code('''{
  "consumer": {
    "consumer_id": "C-1001",
    "wallet_balance": 500.0,
    "arrear_balance": 120.0,
    "load_kw": 3.0,
    "installment": {"total": 120.0, "daily": 2.0, "tenureDays": 60}
  },
  "meter": {"daily_units": 8.5, "max_demand_kw": 2.4},
  "tariff": {
    "slabs": [
      {"upto": 50, "rate": 3.1},
      {"upto": 100, "rate": 3.6},
      {"upto": null, "rate": 4.1}
    ],
    "fixed_charge": 120,
    "duty_rate": 0.05,
    "dps_monthly_rate": 0.015,
    "demand_rate": 250,
    "excess_demand_multiplier": 1.5
  },
  "period_days": 30,
  "billing_date": "2026-11-06"
}''', language="json")
    st.write("The response contains the total deduction, energy/fixed/duty/DPS/installment breakdown, updated wallet and arrear balances, and the ledger lines recorded for this calculation.")

    with st.expander("Monthly invoice and recharge examples"):
        st.markdown("**Monthly summary** - `POST /v1/billing/monthly`. Include `consumer_id`, current balances, a `YYYY-MM` month, and ledger entries with `type` and `amount`.")
        st.code('''{
  "consumer_id": "C-1001",
  "wallet_balance": 466.27,
  "arrear_balance": 118.06,
  "month": "2026-11",
  "ledger_entries": [
    {"type": "ENERGY", "amount": 26.35},
    {"type": "FIXED", "amount": 4.0},
    {"type": "DUTY", "amount": 1.32}
  ]
}''', language="json")
        st.markdown("**Recharge** - `POST /v1/billing/recharge`. Send the current balances, a positive `amount`, and optionally the current installment. The response returns the updated wallet balance.")
        st.code('''{
  "consumer_id": "C-1001",
  "wallet_balance": 466.27,
  "arrear_balance": 118.06,
  "load_kw": 3.0,
  "installment": {"total": 120.0, "daily": 2.0, "tenureDays": 60},
  "amount": 500.0,
  "revise_installment": true
}''', language="json")

    st.subheader("Common errors")
    st.markdown(
        "- `401`: the API key is missing or not allowlisted.\n"
        "- `403`: the client IP is not allowlisted.\n"
        "- `422`: the JSON is invalid or a tariff slab is incomplete.\n"
        "- `503`: one or both allowlists have not been configured."
    )

# --- TAB 10: SOLARNET 360 (DAILY NET-METERING ACCOUNTING & BILLING) ---
with tabs[9]:
    st.header("☀️ SolarNet 360: Net Metering Daily Energy Accounting & Billing")
    st.caption(
        "Layer 1 performs daily provisional import/export accounting and immutable energy-credit ledger tracking; "
        "Layer 2 applies approved monthly BERC net-metering settlement, carry-forward credits, fixed/demand charges, and duty."
    )

    solar_engine: SolarDailyAccountingEngine = st.session_state.solar_engine
    solar_consumers: dict = st.session_state.solar_consumers

    with st.expander("1. Solar Consumer Master (SOLAR_CONSUMER_M)", expanded=not bool(solar_consumers)):
        sc1, sc2, sc3, sc4 = st.columns(4)
        sol_id = sc1.text_input("Consumer Account ID", "SOL-100245")
        sol_meter = sc1.text_input("Meter Serial Number", "SM-BIH-5KW-01")
        sol_cat = sc2.selectbox("Tariff Category", list(st.session_state.categories.keys()), key="solar_cat")
        sol_cycle = sc2.text_input("Billing Cycle (YYYY-MM)", "2026-12")
        sol_load = sc3.number_input("Sanctioned Load (kW)", min_value=0.5, value=5.0, key="solar_load")
        sol_cap = sc3.number_input("Solar Plant Capacity (kW)", min_value=0.5, value=5.0, key="solar_cap")
        sol_comm_date = sc4.date_input("Solar Commissioning Date", value=date(2026, 1, 1), key="solar_comm_date")
        sol_init_credit = sc4.number_input("Opening Energy Credit (kWh)", min_value=0.0, value=0.0, key="solar_init_credit")

        reg_col1, reg_col2, reg_col3 = st.columns(3)
        sol_init_imp_cum = reg_col1.number_input("Initial Import Cumulative Register (kWh)", min_value=0.0, value=1000.0)
        sol_init_exp_cum = reg_col2.number_input("Initial Export Cumulative Register (kWh)", min_value=0.0, value=500.0)
        sol_reg_max = reg_col3.number_input("Meter Register Max (0 = disabled)", min_value=0.0, value=0.0)

        if st.button("Register / Activate Solar Consumer", key="btn_reg_solar"):
            if sol_id in solar_consumers:
                st.warning(f"Solar consumer {sol_id} is already registered.")
            else:
                sc = SolarConsumer(
                    consumer_id=sol_id.strip(),
                    meter_number=sol_meter.strip(),
                    solar_connection_flag=True,
                    tariff_category=sol_cat,
                    solar_commissioning_date=str(sol_comm_date),
                    billing_cycle=sol_cycle.strip(),
                    sanctioned_load_kw=float(sol_load),
                    solar_capacity_kw=float(sol_cap),
                    last_import_cumulative_kwh=float(sol_init_imp_cum),
                    last_export_cumulative_kwh=float(sol_init_exp_cum),
                    energy_credit_balance_kwh=float(sol_init_credit),
                    meter_register_max_kwh=float(sol_reg_max) if sol_reg_max > 0 else None,
                )
                solar_consumers[sc.consumer_id] = sc
                st.success(f"Registered solar consumer {sc.consumer_id} ({sc.meter_number}).")

    if solar_consumers:
        selected_sol_id = st.selectbox("Active Solar Consumer", list(solar_consumers.keys()), key="active_solar_consumer")
        sc: SolarConsumer = solar_consumers[selected_sol_id]
        s_tariff = DataManager.get_tariff(sc.tariff_category)

        c_records = [r for r in solar_engine.energy_records if r.consumer_id == sc.consumer_id]
        c_ledger = [e for e in solar_engine.ledger_entries if e.consumer_id == sc.consumer_id]
        c_bills = [b for b in solar_engine.daily_bills if b.consumer_id == sc.consumer_id]

        month_verified = [
            r for r in c_records
            if r.reading_date.startswith(sc.billing_cycle) and r.reading_status in ACTIVE_READING_STATUSES
        ]
        mtd_import = sum(r.import_kwh or 0.0 for r in month_verified)
        mtd_export = sum(r.export_kwh or 0.0 for r in month_verified)
        mtd_net = mtd_import - mtd_export
        latest_status = c_records[-1].reading_status if c_records else "NO_READINGS"

        # --- Solar Consumer Dashboard (Section 6) ---
        st.subheader(f"Solar Consumer Dashboard · {sc.consumer_id} · {sc.billing_cycle}")
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Total Grid Import (Month)", f"{mtd_import:.2f} kWh")
        m2.metric("Total Grid Export (Month)", f"{mtd_export:.2f} kWh")
        net_label = "Provisional Net Surplus" if mtd_net <= 0 else "Provisional Net Import"
        m3.metric(net_label, f"{abs(mtd_net):.2f} kWh")
        m4.metric("Running Energy Credit", f"{sc.energy_credit_balance_kwh:.2f} kWh")
        m5.metric("Latest Reading Status", latest_status)

        if month_verified:
            chart_df = pd.DataFrame([
                {"Date": r.reading_date, "Import (kWh)": r.import_kwh, "Export (kWh)": r.export_kwh}
                for r in month_verified
            ]).set_index("Date")
            st.bar_chart(chart_df)

        if c_bills and c_bills[-1].underperformance_alert:
            alert = c_bills[-1].underperformance_alert
            if alert.get("severity") == "ALERT":
                st.error(f"Solar Performance Alert ({alert['status']}): {alert['message']}")
            elif alert.get("severity") == "WARNING":
                st.warning(f"Solar Monitoring Notice ({alert['status']}): {alert['message']}")

        st.divider()

        # --- Daily MDM Ingestion & Corrections ---
        ingest_col, corr_col = st.columns([2, 1])
        with ingest_col:
            st.subheader("2. Daily MDM Reading Processing")
            d1, d2, d3 = st.columns(3)
            sol_date = d1.date_input("Reading Date", value=date(2026, 12, 1), key="solar_read_date")
            sol_source = d2.selectbox("MDM Source Type", ["INTERVAL", "CUMULATIVE_DELTA"], key="solar_source_type")
            sol_meter_status = d3.selectbox("Meter / Comm Status", ["OK", "MISSING", "COMM_FAILURE"], key="solar_meter_status")

            if sol_source == "INTERVAL":
                v1, v2, v3 = st.columns(3)
                in_imp = v1.number_input("Daily Grid Import (kWh)", min_value=0.0, value=12.0, step=0.5)
                in_exp = v2.number_input("Daily Grid Export (kWh)", min_value=0.0, value=18.0, step=0.5)
                in_md = v3.number_input("Max Demand (kW)", min_value=0.0, value=sc.sanctioned_load_kw, step=0.1, key="sol_md_int")
                in_imp_cum, in_exp_cum = None, None
            else:
                st.caption(
                    f"Last Cumulative Snapshots — Import: **{sc.last_import_cumulative_kwh}** kWh | "
                    f"Export: **{sc.last_export_cumulative_kwh}** kWh"
                )
                v1, v2, v3 = st.columns(3)
                in_imp_cum = v1.number_input("Today Import Cumulative (kWh)", min_value=0.0, value=(sc.last_import_cumulative_kwh or 0.0) + 12.0, step=0.5)
                in_exp_cum = v2.number_input("Today Export Cumulative (kWh)", min_value=0.0, value=(sc.last_export_cumulative_kwh or 0.0) + 18.0, step=0.5)
                in_md = v3.number_input("Max Demand (kW)", min_value=0.0, value=sc.sanctioned_load_kw, step=0.1, key="sol_md_cum")
                in_imp, in_exp = None, None

            sol_gen = st.number_input("Optional Solar Generation Meter Reading (kWh; 0 if unavailable)", min_value=0.0, value=0.0)

            if st.button("Process Daily Solar Accounting", key="btn_process_solar_daily"):
                try:
                    out = solar_engine.process_daily_reading(
                        consumer=sc,
                        tariff=s_tariff,
                        reading_date=str(sol_date),
                        source_type=sol_source,
                        daily_import_kwh=in_imp,
                        daily_export_kwh=in_exp,
                        import_cumulative_kwh=in_imp_cum,
                        export_cumulative_kwh=in_exp_cum,
                        meter_status=sol_meter_status,
                        max_demand_kw=in_md,
                        solar_generation_kwh=sol_gen if sol_gen > 0 else None,
                    )
                    if out["status"] == "POSTED":
                        b = out["daily_bill"]
                        st.success(
                            f"Posted {b['reading_date']}: Net = {b['daily_net_kwh']:+.2f} kWh | "
                            f"Closing Credit = {b['closing_credit_kwh']:.2f} kWh | "
                            f"Provisional Energy Payable = ₹{b['provisional_payable_energy_only']:.2f}"
                        )
                    elif out["status"] == "NO_POSTING_MISSING_DATA":
                        st.warning("MDM missing/comm-failure logged. Not treated as zero consumption; credit balance unchanged.")
                    else:
                        st.error(f"Validation failed ({out['energy_record']['reading_status']}): {out.get('reason')}")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

        with corr_col:
            st.subheader("Reversal & Replacement")
            active_dates = [r.reading_date for r in c_records if r.reading_status in ACTIVE_READING_STATUSES]
            if active_dates:
                corr_date = st.selectbox("Date to Correct", active_dates, key="solar_corr_date")
                corr_imp = st.number_input("Corrected Import (kWh)", min_value=0.0, value=10.0, key="corr_imp")
                corr_exp = st.number_input("Corrected Export (kWh)", min_value=0.0, value=10.0, key="corr_exp")
                corr_reason = st.text_input("Correction Reason", "MDM register audit correction")
                if st.button("Reverse & Replace Reading", key="btn_corr_solar"):
                    try:
                        solar_engine.correct_daily_reading(
                            consumer=sc,
                            tariff=s_tariff,
                            reading_date=corr_date,
                            corrected_import_kwh=corr_imp,
                            corrected_export_kwh=corr_exp,
                            reason=corr_reason,
                        )
                        st.success(f"Reversed & replaced reading for {corr_date}.")
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))
            else:
                st.info("Post at least one verified reading to enable reversal & replacement.")

        # --- Tables View (Section 5.B) ---
        st.subheader("3. SolarNet 360 Accounting Tables")
        t_energy, t_ledger, t_bills, t_settle = st.tabs([
            "SOLAR_DAILY_ENERGY_T",
            "SOLAR_ENERGY_LEDGER_T",
            "SOLAR_DAILY_BILL_T (Provisional)",
            "Layer 2: Monthly Regulatory Settlement",
        ])

        with t_energy:
            if c_records:
                st.dataframe(pd.DataFrame([r.as_dict() for r in c_records]), use_container_width=True)
            else:
                st.info("No energy records yet.")

        with t_ledger:
            if c_ledger:
                st.dataframe(pd.DataFrame([e.as_dict() for e in c_ledger]), use_container_width=True)
            else:
                st.info("No energy ledger entries yet.")

        with t_bills:
            if c_bills:
                st.dataframe(pd.DataFrame([b.as_dict() for b in c_bills]), use_container_width=True)
            else:
                st.info("No provisional daily bills yet.")

        with t_settle:
            st.caption(
                f"Active billing period: **{sc.billing_cycle}**. Executes approved BERC net-metering settlement, "
                "carry-forward of surplus energy credit, monthly telescopic slabs, fixed/demand charges, and duty."
            )
            s_md = st.number_input("Recorded Monthly Max Demand (kW)", min_value=0.0, value=sc.sanctioned_load_kw, key="sol_settle_md")
            s_demand_tariff = st.checkbox("Apply 75% Contract Demand Billing Floor (Demand-Based Tariff)", value=False)
            if st.button(f"Run Monthly Solar Settlement ({sc.billing_cycle})", key="btn_solar_settle"):
                try:
                    s_res = SolarMonthlySettlementEngine().settle(
                        consumer=sc,
                        tariff=s_tariff,
                        billing_period=sc.billing_cycle,
                        energy_records=c_records,
                        ledger_entries=c_ledger,
                        daily_bills=c_bills,
                        recorded_max_demand_kw=s_md,
                        is_demand_tariff=s_demand_tariff,
                    )
                    st.session_state.solar_settlements.append(s_res)
                    st.session_state[f"pdf_solar_{sc.consumer_id}_{s_res['billing_period']}"] = (
                        PDFGenerator.generate_solar_settlement_bill(sc, s_res)
                    )
                    st.success(f"Settled {s_res['billing_period']}. Next cycle: {s_res['next_billing_period']}")
                    st.json(s_res)
                except ValueError as exc:
                    st.error(str(exc))

            for s_item in st.session_state.solar_settlements:
                if s_item["consumer_id"] == sc.consumer_id:
                    pkey = f"pdf_solar_{sc.consumer_id}_{s_item['billing_period']}"
                    if pkey in st.session_state and isinstance(st.session_state[pkey], bytes):
                        st.download_button(
                            f"⬇️ Download Solar Settlement PDF ({s_item['billing_period']})",
                            data=st.session_state[pkey],
                            file_name=f"Solar_Settlement_{sc.consumer_id}_{s_item['billing_period']}.pdf",
                            mime="application/pdf",
                        )
