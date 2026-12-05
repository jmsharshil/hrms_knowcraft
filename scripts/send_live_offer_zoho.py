"""
Full end-to-end V2 Zoho Sign test for Zeelsh sonagara (app_id=9430fb97-2266-4e08-bd45-3edc720c9068):
1. Create/update sample 6,00,000 CTC SalaryAnnexure so offer fields are populated.
2. Run send_salary_annexure_v2_zoho(app, annexure).
3. Move application status to approved_annexure.
4. Run send_offer_letter_v2_zoho(app, is_quicksend=True, role_overrides={'hr': ('Zeelsh HR Test', 'zeelsh820@gmail.com')})
5. Verify Zoho Sign live request status and saved OfferDocument.
"""
import django, os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from decimal import Decimal
from django.utils import timezone
from onboarding.models import JobApplication, SalaryAnnexure, OfferDocument
from onboarding.utils.zoho_sign import (
    get_access_token,
    send_salary_annexure_v2_zoho,
    send_offer_letter_v2_zoho,
)

APP_ID = '9430fb97-2266-4e08-bd45-3edc720c9068'
app = JobApplication.objects.get(id=APP_ID)
print(f'Candidate: {app.candidate_name} <{app.candidate_email}>')
print(f'Initial app status: {app.status}')

# 1. Create/update 6,00,000 CTC SalaryAnnexure
desig = (app.job.designation.name if app.job and app.job.designation else None) or 'Advanced Analyst'
annexure, created = SalaryAnnexure.objects.update_or_create(
    job_application=app,
    defaults={
        'designation': desig,
        'effective_from': app.joining_date or timezone.now().date(),
        'ctc_annual': Decimal('600000.00'),
        'basic_da': Decimal('22500.00'),
        'basket_allowances': Decimal('22500.00'),
        'hra': Decimal('11250.00'),
        'conveyance_allowance': Decimal('1600.00'),
        'telephone_internet_allowance': Decimal('1000.00'),
        'meals_allowance': Decimal('2200.00'),
        'special_allowance': Decimal('6450.00'),
        'gross_monthly': Decimal('45000.00'),
        'employer_pf': Decimal('1800.00'),
        'employer_gratuity': Decimal('1082.00'),
        'employer_insurance': Decimal('2118.00'),
        'employer_total': Decimal('5000.00'),
        'employee_pf': Decimal('1800.00'),
        'employee_pt': Decimal('200.00'),
        'employee_total': Decimal('2000.00'),
        'net_monthly': Decimal('43000.00'),
        'status': 'approved',
    },
)
print(f'SalaryAnnexure {"created" if created else "updated"}: id={annexure.id} ctc={annexure.ctc_annual}')

# 2. Generate Salary Annexure PDF via V2 helper
sa_res = send_salary_annexure_v2_zoho(app, annexure)
print(f'\nStep 3 (Salary Annexure) result: {json.dumps(sa_res, indent=2, default=str)}')

# 3. Put app in approved_annexure status so Step 4 runs authentic transition
app.status = 'approved_annexure'
app._skip_engine_trigger = True
app.save(update_fields=['status'])
print(f'\nSet app status -> {app.status}')

# 4. Dispatch Offer Letter LIVE via Zoho Sign (overriding HR signer to zeelsh820@gmail.com)
offer_res = send_offer_letter_v2_zoho(
    app,
    is_quicksend=True,
    role_overrides={'hr': ('Zeelsh HR Test', 'zeelsh820@gmail.com')},
)
print(f'\nStep 4 (Offer Letter LIVE Zoho) result:\n{json.dumps(offer_res, indent=2, default=str)}')

# 5. Verify DB & Zoho state
app.refresh_from_db()
print(f'\nFinal app status: {app.status}')
od = OfferDocument.objects.filter(application=app).order_by('-created_at').first()
if od:
    print(f'OfferDocument: id={od.id} status={od.status} zoho_document_id={od.zoho_document_id}')
    print(f'Signed file: {od.signed_file} | url: {od.signed_file.url if od.signed_file else None}')

req_id = offer_res.get('request_id')
if req_id:
    token = get_access_token()
    z_resp = req.get(
        f'https://sign.zoho.in/api/v1/requests/{req_id}',
        headers={'Authorization': f'Zoho-oauthtoken {token}'},
        timeout=15,
    )
    rz = z_resp.json().get('requests', {})
    print(f'\nZoho Live Request {req_id}:')
    print(f'  request_status = {rz.get("request_status")}')
    print(f'  request_name   = {rz.get("request_name")}')
    for act in rz.get('actions', []):
        print(f'  action[{act.get("signing_order")}]: role={act.get("role")} name={act.get("recipient_name")} email={act.get("recipient_email")} status={act.get("action_status")}')
