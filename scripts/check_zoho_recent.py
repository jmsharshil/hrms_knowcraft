import django, os, sys, json, requests as req
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

from onboarding.utils.zoho_sign import get_access_token
from onboarding.models import DocumentEsignTask

token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}

# Check Undertaking DocumentEsignTask if any exist in DB
tasks = DocumentEsignTask.objects.filter(doc_type='UNDERTAKING').exclude(zoho_request_id__isnull=True).order_by('-created_at')[:3]
print(f'Undertaking tasks in DB: {tasks.count()}')
for t in tasks:
    print(f'  id={t.id} status={t.status} req={t.zoho_request_id}')
    if t.raw_response:
        df = t.raw_response.get('requests', {}).get('document_fields', [])
        for d in df:
            for f in d.get('fields', []):
                print(f"    raw field: label={f.get('field_label')!r} name={f.get('field_name')!r} default={f.get('default_value')!r} val={f.get('field_value')!r}")

# Also list recent Zoho Sign requests
r = req.get('https://sign.zoho.in/api/v1/requests', headers=headers, params={'data': json.dumps({'page_context': {'row_count': 5, 'start_index': 1}})}, timeout=15)
print('\nRecent Zoho Sign requests:')
for rq in r.json().get('requests', []):
    print(f"  req_id={rq.get('request_id')} name={rq.get('request_name')!r} status={rq.get('request_status')}")

# Check details of recent request if any
recent = r.json().get('requests', [])
if recent:
    rid = recent[0].get('request_id')
    rd = req.get(f'https://sign.zoho.in/api/v1/requests/{rid}', headers=headers, timeout=15).json().get('requests', {})
    print(f'\nDetail of {rid} ({rd.get("request_name")!r}):')
    for df in rd.get('document_fields', []):
        for f in df.get('fields', [])[:10]:
            print(f"  keys={list(f.keys())}")
            print(f"  label={f.get('field_label')!r} name={f.get('field_name')!r} default={f.get('default_value')!r}")
