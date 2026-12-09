"""
Verify field_value population inside Zoho Sign createdocument response (draft mode -> delete).
"""
import django, os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from datetime import datetime
from django.conf import settings
from django.utils import timezone
from onboarding.models import JobApplication
from onboarding.utils.zoho_sign import get_access_token, build_offer_letter_v2_prefill

ZOHO_SIGN_URL = "https://sign.zoho.in/api/v1"
APP_ID = '9430fb97-2266-4e08-bd45-3edc720c9068'
template_id = settings.ZOHO_OFFER_LETTER_TEMPLATE_ID

app = JobApplication.objects.get(id=APP_ID)
token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}

tpl_resp = req.get(f'{ZOHO_SIGN_URL}/templates/{template_id}', headers=headers, timeout=15)
tpl_data = tpl_resp.json().get('templates', {})

annexure = getattr(app, 'salary_annexure', None)
prefill = build_offer_letter_v2_prefill(app, annexure, None)

ZOHO_DATE_FMTS = {
    'dd MMM yyyy': '%d %b %Y',
    'MMM dd yyyy': '%b %d %Y',
    'dd/MM/yyyy': '%d/%m/%Y',
    'MM/dd/yyyy': '%m/%d/%Y',
    'dd-MM-yyyy': '%d-%m-%Y',
    'yyyy-MM-dd': '%Y-%m-%d',
}

def format_zoho_date(iso_str, zoho_fmt):
    dt = datetime.strptime(iso_str[:10], '%Y-%m-%d').date()
    return dt.strftime(ZOHO_DATE_FMTS.get(zoho_fmt, '%d/%m/%Y'))

text_lookup = {}
for k, v in prefill.get('field_text_data', {}).items():
    text_lookup[k] = v
    text_lookup[k.lower()] = v

date_lookup = {}
for k, v in prefill.get('field_date_data', {}).items():
    date_lookup[k] = v
    date_lookup[k.lower()] = v

field_text_data = {}
field_date_data = {}
for df in tpl_data.get('document_fields', []):
    for fld in df.get('fields', []):
        label = fld.get('field_label') or ''
        fname = (fld.get('field_name') or '').strip()
        cat = fld.get('field_category')
        if not label:
            continue
        if cat == 'datefield':
            raw_iso = date_lookup.get(fname) or date_lookup.get(fname.lower()) or date_lookup.get(label) or date_lookup.get(label.lower())
            if raw_iso:
                field_date_data[label] = format_zoho_date(raw_iso, fld.get('date_format', ''))
            elif fld.get('is_mandatory'):
                field_date_data[label] = format_zoho_date(timezone.now().date().isoformat(), fld.get('date_format', ''))
        elif cat == 'textfield':
            val = text_lookup.get(fname)
            if val is None:
                val = text_lookup.get(fname.lower())
            if val is None:
                val = text_lookup.get(label) or text_lookup.get(label.lower())
            if val is None and label == 'Text-mrn4a3gj':
                val = text_lookup.get('Designation', '')
            if val is None and fld.get('is_mandatory'):
                val = ''
            if val is not None:
                field_text_data[label] = val

actions = []
for idx, tpl_act in enumerate(tpl_data.get('actions', []), start=1):
    role = tpl_act.get('role', 'candidate')
    act_entry = {
        'action_id': tpl_act.get('action_id'),
        'role': role,
        'action_type': tpl_act.get('action_type', 'SIGN'),
        'signing_order': tpl_act.get('signing_order', idx),
        'verify_recipient': tpl_act.get('verify_recipient', False),
    }
    if 'candidate' in role.lower():
        act_entry['recipient_name'] = app.candidate_name
        act_entry['recipient_email'] = app.candidate_email
    else:
        act_entry['recipient_name'] = tpl_act.get('recipient_name') or 'HR Manager'
        act_entry['recipient_email'] = tpl_act.get('recipient_email') or settings.DEFAULT_FROM_EMAIL
    actions.append(act_entry)

payload = {
    'data': json.dumps({
        'templates': {
            'request_name': f'VERIFY Offer Letter - {app.candidate_name}',
            'actions': actions,
            'field_data': {'field_text_data': field_text_data, 'field_date_data': field_date_data},
            'notes': 'Draft field_value check',
        }
    }),
    'is_quicksend': False,
}

post_resp = req.post(f'{ZOHO_SIGN_URL}/templates/{template_id}/createdocument', headers=headers, data=payload, timeout=30)
resp_data = post_resp.json()
req_obj = resp_data.get('requests', {})
req_id = req_obj.get('request_id')
print('Status:', post_resp.status_code, 'request_id:', req_id)

empty_fields = []
filled_fields = []
for df in req_obj.get('document_fields', []):
    for f in df.get('fields', []):
        fv = f.get('field_value')
        dv = f.get('default_value')
        info = f"{f.get('field_label')} ({f.get('field_name')}) = field_value:{fv!r} default:{dv!r}"
        if fv in (None, '') and dv in (None, ''):
            empty_fields.append(info)
        else:
            filled_fields.append(info)

print(f'Filled fields: {len(filled_fields)} | Empty fields: {len(empty_fields)}')
for line in filled_fields[:20]:
    print('  OK   ', line)
if empty_fields:
    print('EMPTY:')
    for line in empty_fields[:20]:
        print('  EMPTY', line)

if req_id:
    del_resp = req.put(f'{ZOHO_SIGN_URL}/requests/{req_id}/delete', headers=headers, timeout=15)
    print('Deleted draft:', del_resp.status_code)
