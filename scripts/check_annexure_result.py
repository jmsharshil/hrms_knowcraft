import django, os, sys, io, json, pdfplumber, requests as req
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

from django.conf import settings
from onboarding.models import JobApplication
from onboarding.utils.zoho_sign import get_access_token

print('ZOHO_SALARY_ANNEXURE_TEMPLATE_ID:', repr(settings.ZOHO_SALARY_ANNEXURE_TEMPLATE_ID))
print('ZOHO_OFFER_LETTER_TEMPLATE_ID:', repr(settings.ZOHO_OFFER_LETTER_TEMPLATE_ID))

app = JobApplication.objects.get(id='37744445-46af-43a5-b5eb-8fe20ce82a14')
pdf_bytes = app.documents.salary_annexure.read()
with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
    print(f'raluuu Salary Annexure pages: {len(pdf.pages)}')
    for i, p in enumerate(pdf.pages):
        print(f'--- Page {i+1} ---')
        print((p.extract_text() or '')[:500])

token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}
r = req.get('https://sign.zoho.in/api/v1/requests/1890000002118113', headers=headers, timeout=15)
rj = r.json().get('requests', {})
print('\nZoho request 1890000002118113 fields populated:')
for df in rj.get('document_fields', []):
    for f in df.get('fields', [])[:15]:
        print(f"  {f.get('field_label')!r:28s} val={f.get('field_value')!r}")
