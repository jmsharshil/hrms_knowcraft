import django, os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from django.conf import settings
from onboarding.utils.zoho_sign import get_access_token

token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}

r_list = req.get('https://sign.zoho.in/api/v1/templates', headers=headers, timeout=15)
print('=== TEMPLATES LIST ===')
print('Status:', r_list.status_code)
for t in r_list.json().get('templates', []):
    print(f"  id={t.get('template_id')} name={t.get('template_name')!r} owner={t.get('owner_email')} deleted={t.get('is_deleted')}")

tid = settings.ZOHO_OFFER_LETTER_TEMPLATE_ID
print(f'\n=== TEMPLATE DETAIL: {tid} ===')
r_tpl = req.get(f'https://sign.zoho.in/api/v1/templates/{tid}', headers=headers, timeout=15)
with open('scripts/zoho_tpl_debug.json', 'w', encoding='utf-8') as f:
    json.dump(r_tpl.json(), f, indent=2)
print(f'Saved full JSON to scripts/zoho_tpl_debug.json (status={r_tpl.status_code})')

tpl = r_tpl.json().get('templates', {})
print('Top-level keys:', list(tpl.keys()))
print('template_name:', tpl.get('template_name'))
print('actions:')
for a in tpl.get('actions', []):
    print(json.dumps(a, indent=2))
