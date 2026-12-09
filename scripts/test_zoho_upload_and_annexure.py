"""
1. Test whether Zoho Sign API (POST /api/v1/templates) parses text tags in Offer Letter - Zoho Template Ready.docx.
   If created with 0 parsed fields, clean it up so we don't leave junk in Zoho Sign.
2. Test sending Salary Annexure for approval for candidate 'raluuu' (37744445-46af-43a5-b5eb-8fe20ce82a14)
   via GenerateSalaryAnnexureV2API (POST /api/application/<id>/generate-salary-annexure/).
3. Verify SalaryAnnexure, SalaryAnnexureHistory, documents.salary_annexure, status='salary_annexure_review',
   and EmailLog / WhatsAppLog entries created by send_salary_annexure_email().
"""
import django, os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from rest_framework.test import APIClient
from accounts.models import User
from onboarding.models import JobApplication, SalaryAnnexure, SalaryAnnexureHistory, EmailLog, WhatsAppLog
from onboarding.utils.zoho_sign import get_access_token

ZOHO_SIGN_URL = "https://sign.zoho.in/api/v1"

# --- PART 1: Check Zoho Sign POST /templates text-tag upload capability ---
print('=== PART 1: Testing Zoho Sign template upload for Offer Letter - Zoho Template Ready.docx ===')
token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}

tpl_payload = {
    'data': json.dumps({
        'templates': {
            'template_name': 'Offer Letter V2 - Clean Text Tags (Test)',
            'is_sequential': True,
            'email_reminders': True,
            'reminder_period': 1,
            'actions': [
                {'role': 'HR', 'action_type': 'SIGN', 'signing_order': 1},
                {'role': 'Candidate', 'action_type': 'SIGN', 'signing_order': 2},
            ],
        }
    }),
    'process_texttags': 'true',
}

with open('Offer Letter - Zoho Template Ready.docx', 'rb') as fp:
    resp = req.post(
        f'{ZOHO_SIGN_URL}/templates',
        headers=headers,
        files={'file': ('Offer Letter - Zoho Template Ready.docx', fp, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        data=tpl_payload,
        timeout=30,
    )
print(f'POST /templates status={resp.status_code}')
rj = resp.json()
print('Response keys:', list(rj.keys()), 'code:', rj.get('code'), 'message:', rj.get('message'))
if resp.status_code < 400 and rj.get('templates'):
    created_tpl = rj['templates']
    new_tid = created_tpl.get('template_id')
    df = created_tpl.get('document_fields', [])
    fld_count = sum(len(d.get('fields', [])) for d in df)
    print(f'Created template_id={new_tid} | parsed document_fields count={fld_count}')
    if fld_count == 0:
        print('API /api/v1/templates does NOT auto-parse {{TF:PF:...}} text tags — deleting empty template...')
        del_r = req.put(f'{ZOHO_SIGN_URL}/templates/{new_tid}/delete', headers=headers, timeout=15)
        print(f'Cleanup template status={del_r.status_code} body={del_r.text[:200]}')
    else:
        print('SUCCESS! Parsed fields from text tags:', [f.get('field_label') for d in df for f in d.get('fields', [])][:15])
else:
    print('Upload response:', json.dumps(rj, indent=2)[:800])

# --- PART 2: Test Sending Salary Annexure for Approval via V2 API ---
print('\n=== PART 2: Test Sending Salary Annexure for Approval ===')
APP_ID = '37744445-46af-43a5-b5eb-8fe20ce82a14'
app = JobApplication.objects.get(id=APP_ID)
print(f'Candidate: {app.candidate_name} <{app.candidate_email}> | initial status={app.status}')

user = User.objects.filter(role='admin', is_active=True).first() or User.objects.filter(is_active=True).first()
print(f'Acting user: {user.name} <{user.email}> (role={user.role})')

client = APIClient()
client.force_authenticate(user=user)

api_resp = client.post(
    f'/api/application/{APP_ID}/generate-salary-annexure/',
    {'offered_ctc': 720000, 'joining_date': '2026-06-01'},
    format='json',
    HTTP_HOST='localhost',
)
print(f'API HTTP status: {api_resp.status_code}')
print('API JSON:', json.dumps(api_resp.json(), indent=2, default=str))

app.refresh_from_db()
print(f'\nPost-API app status: {app.status}')
sa = getattr(app, 'salary_annexure', None)
if sa:
    print(f'SalaryAnnexure: id={sa.id} status={sa.status} ctc={sa.ctc_annual} gross={sa.gross_monthly} net={sa.net_monthly}')
    hist = SalaryAnnexureHistory.objects.filter(annexure=sa)
    print(f'SalaryAnnexureHistory entries ({hist.count()}):', [(h.action, str(h.performed_by)) for h in hist])

try:
    docs = app.documents
    print(f'documents.salary_annexure: {docs.salary_annexure} | url={docs.salary_annexure.url if docs.salary_annexure else None}')
except Exception as e:
    print('documents error:', e)

recent_emails = EmailLog.objects.filter(candidate=app, event='salary_annexure_approval').order_by('-sent_at')[:5]
print(f'\nEmailLogs (salary_annexure_approval): {recent_emails.count()}')
for el in recent_emails:
    print(f'  to={el.recipient_email} status={el.status} subject={el.subject!r} err={el.error_message!r}')

recent_wa = WhatsAppLog.objects.filter(candidate=app, event='salary_annexure_approval').order_by('-sent_at')[:5]
print(f'WhatsAppLogs (salary_annexure_approval): {recent_wa.count()}')
for wl in recent_wa:
    print(f'  to={wl.recipient_phone} status={wl.status} err={wl.error_message!r}')
