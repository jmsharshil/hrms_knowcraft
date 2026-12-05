import django, os, sys, json, requests as req
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

from onboarding.utils.zoho_sign import get_access_token
from onboarding.models import JobApplication, ApprovalNote

token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}

r = req.get('https://sign.zoho.in/api/v1/requests/1890000002118014', headers=headers, timeout=15)
rj = r.json().get('requests', {})
print('Draft status:', rj.get('request_status'))
for df in rj.get('document_fields', []):
    for f in df.get('fields', [])[:25]:
        print(f"  {f.get('field_label')!r:25s} name={f.get('field_name')!r:25s} val={f.get('default_value')!r}")

d = req.put('https://sign.zoho.in/api/v1/requests/1890000002118014/delete', headers=headers, timeout=15)
print('\nCleanup PUT /delete:', d.status_code, d.text[:200])

app = JobApplication.objects.get(id='9430fb97-2266-4e08-bd45-3edc720c9068')
print('\nJobApplication job/mrf:')
print('  job:', app.job)
print('  desig:', getattr(getattr(app.job, 'designation', None), 'name', None))
print('  dept:', getattr(getattr(app.job, 'department', None), 'name', None))
print('  mrf:', getattr(app.job, 'mrf', None))
for an in ApprovalNote.objects.filter(candidate=app):
    print('  ApprovalNote:', an.id, json.dumps(an.payload)[:500])
