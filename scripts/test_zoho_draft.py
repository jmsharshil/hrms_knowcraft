"""
Non-destructive Zoho Sign template test (is_quicksend=False -> draft only, 0 emails sent).
Maps logical prefill keys (field_name) to template field_labels and respects each CustomDate field's date_format.
"""
import django, os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from datetime import datetime, date
from django.conf import settings
from django.utils import timezone
from onboarding.models import JobApplication
from onboarding.utils.zoho_sign import get_access_token, build_offer_letter_v2_prefill, download_zoho_sign_pdf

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

# Normalize case-insensitive lookup maps from logical field_name -> value
text_lookup = {}
for k, v in prefill.get('field_text_data', {}).items():
    text_lookup[k] = v
    text_lookup[k.lower()] = v

# Convert Zoho date format token to Python strftime
ZOHO_DATE_FMTS = {
    'dd MMM yyyy': '%d %b %Y',
    'MMM dd yyyy': '%b %d %Y',
    'dd/MM/yyyy': '%d/%m/%Y',
    'MM/dd/yyyy': '%m/%d/%Y',
    'dd-MM-yyyy': '%d-%m-%Y',
    'yyyy-MM-dd': '%Y-%m-%d',
}

def format_zoho_date(iso_str, zoho_fmt):
    try:
        dt = datetime.strptime(iso_str[:10], '%Y-%m-%d').date()
    except Exception:
        return iso_str
    py_fmt = ZOHO_DATE_FMTS.get(zoho_fmt, '%d/%m/%Y')
    return dt.strftime(py_fmt)

date_lookup = {}
for k, v in prefill.get('field_date_data', {}).items():
    date_lookup[k] = v
    date_lookup[k.lower()] = v

# Map template document_fields using field_label (what Zoho API keys on)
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
                # Unnamed row 2 in Annexure A table on page 2 -> Designation
                val = text_lookup.get('Designation', '')
            if val is None and fld.get('is_mandatory'):
                val = ''
            if val is not None:
                field_text_data[label] = val

mapped_prefill = {
    'field_text_data': field_text_data,
    'field_date_data': field_date_data,
}

# Build actions from tpl_data actions preserving non-candidate signers (e.g. HR)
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

print('Actions to send:')
print(json.dumps(actions, indent=2))
print(f'\nMapped text fields ({len(field_text_data)}):', list(field_text_data.keys())[:15])
print(f'Mapped date fields ({len(field_date_data)}):', field_date_data)

payload = {
    'data': json.dumps({
        'templates': {
            'request_name': f'DRAFT TEST Offer Letter - {app.candidate_name}',
            'actions': actions,
            'field_data': mapped_prefill,
            'notes': 'Draft test for template field validation.',
        }
    }),
    'is_quicksend': False,
}

post_resp = req.post(f'{ZOHO_SIGN_URL}/templates/{template_id}/createdocument', headers=headers, data=payload, timeout=30)
print(f'\ncreatedocument status: {post_resp.status_code}')
resp_data = post_resp.json()
print(json.dumps(resp_data, indent=2)[:3000])

if post_resp.status_code < 400:
    req_id = resp_data.get('requests', {}).get('request_id')
    print(f'\nSUCCESS creating draft! request_id={req_id}')
    if req_id:
        try:
            pdf_bytes = download_zoho_sign_pdf(req_id)
            with open('scripts/test_zoho_draft.pdf', 'wb') as pf:
                pf.write(pdf_bytes)
            print(f'Downloaded draft PDF ({len(pdf_bytes)} bytes) -> scripts/test_zoho_draft.pdf')
        except Exception as e:
            print(f'Download PDF failed: {e}')
        # Clean up draft request in Zoho Sign so Zoho Sign account stays tidy
        del_resp = req.delete(f'{ZOHO_SIGN_URL}/requests/{req_id}/delete', headers=headers, timeout=15)
        print(f'Draft cleanup status={del_resp.status_code} body={del_resp.text[:300]}')
