"""
Test creating a clean Offer Letter V2 template in Zoho Sign via POST /api/v1/templates
using ONLY 'file' + 'data' (no extra top-level form parameters).
Checks whether all 72 {{TF:PF:...}} and {{S:R1*}}/{{S:R2*}}/{{SD:R2*}} tags parse automatically.
"""
import django, os, sys, json, requests as req
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

from onboarding.utils.zoho_sign import get_access_token

ZOHO_SIGN_URL = 'https://sign.zoho.in/api/v1'
token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}

payload = {
    'data': json.dumps({
        'templates': {
            'template_name': 'Offer Letter V2 - Clean Text Tags',
            'is_sequential': True,
            'email_reminders': True,
            'reminder_period': 1,
            'expiration_days': 2,
            'actions': [
                {
                    'role': 'R1',
                    'recipient_name': 'Nikita Kulabker',
                    'recipient_email': 'nkulabker@knowcraft.in',
                    'action_type': 'SIGN',
                    'signing_order': 1,
                    'verify_recipient': False,
                },
                {
                    'role': 'R2',
                    'recipient_name': 'Candidate',
                    'recipient_email': '',
                    'action_type': 'SIGN',
                    'signing_order': 2,
                    'verify_recipient': False,
                },
            ],
        }
    })
}

with open('Offer Letter - Zoho Template Ready.docx', 'rb') as fp:
    resp = req.post(
        f'{ZOHO_SIGN_URL}/templates',
        headers=headers,
        files={'file': ('Offer Letter - Zoho Template Ready.docx', fp, 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        data=payload,
        timeout=30,
    )

print(f'POST /templates status={resp.status_code}')
rj = resp.json()
print('code:', rj.get('code'), 'message:', rj.get('message'))
if resp.status_code < 400 and rj.get('templates'):
    tpl = rj['templates']
    tid = tpl.get('template_id')
    df = tpl.get('document_fields', [])
    doc_flds = [f for d in df for f in d.get('fields', [])]
    act_flds = [f for a in tpl.get('actions', []) for f in a.get('fields', [])]
    print(f'Created template_id={tid}')
    print(f'  document_fields ({len(doc_flds)}): {[f.get("field_label") for f in doc_flds]}')
    print(f'  action fields ({len(act_flds)}): {[(a.get("role"), f.get("field_label")) for a in tpl.get("actions", []) for f in a.get("fields", [])]}')
    if len(doc_flds) == 0 and len(act_flds) == 0:
        print('0 fields parsed by API — deleting empty template...')
        dr = req.put(f'{ZOHO_SIGN_URL}/templates/{tid}/delete', headers=headers, timeout=15)
        print('Deleted:', dr.status_code, dr.text[:200])
else:
    print(json.dumps(rj, indent=2)[:1500])
