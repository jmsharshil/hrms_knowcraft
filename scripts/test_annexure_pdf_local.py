"""
Local test: generate a Salary Annexure PDF with realistic mock data
to verify the pdf_maker renders correctly.

Usage:
    .venv\Scripts\python.exe scripts\test_annexure_pdf_local.py
Output: scripts\test_salary_annexure.pdf
"""
import os, sys, types

# --- Minimal stub so we can import pdf_maker without Django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "hrms_knowcraft.settings")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import django
django.setup()

from onboarding.utils.pdf_maker import generate_salary_annexure_pdf

# ---- Mock SalaryAnnexure object ----
class MockAnnexure:
    id = "test-001"
    designation = "Associate Analyst"
    basic_da = 27000       # 45% of 60k
    basket_allowances = 27000  # 45% of 60k
    gross_monthly = 54000  # 90% of 60k
    net_monthly = 51000    # 85% of 60k
    ctc_annual = 720000    # 60k/month
    employer_pf = 1800
    employer_esic = 0
    employer_insurance = 0
    employer_variable_component = 0
    employer_gratuity = 0
    employer_total = 1800
    employee_pf = 1800
    employee_esic = 0
    employee_pt = 200
    employee_total = 2000
    hra = 0
    medical_allowance = 0
    leave_travel_allowance = 0
    telephone_internet_allowance = 0
    books_periodicals = 0
    uniform_allowance = 0
    driver_salary = 0
    car_maintenance = 0
    meals_allowance = 0
    special_allowance = 0
    children_education_allowance = 0
    conveyance_allowance = 0
    notes = None

class MockJob:
    class designation:
        name = "Associate Analyst"
    class department:
        name = "Research & Analytics"
    mrf = None

class MockApp:
    candidate_name = "Test Candidate"
    job = MockJob()

ann = MockAnnexure()
ann.job_application = MockApp()

print("Generating Salary Annexure PDF...")
filename, pdf_bytes, mime = generate_salary_annexure_pdf(ann)
out_path = os.path.join(os.path.dirname(__file__), "test_salary_annexure.pdf")
with open(out_path, "wb") as f:
    f.write(pdf_bytes)
print(f"✅ PDF generated: {out_path} ({len(pdf_bytes):,} bytes)")
print(f"   Filename: {filename}")
