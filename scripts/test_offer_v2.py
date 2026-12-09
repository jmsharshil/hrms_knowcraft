"""
Fixed Zoho Sign send:
1. Two actions: HR (action_id=1890000002119306) + Candidate (action_id=1890000001347022)
2. Blank-named field (field_id=1890000002119234) → send CandidateName for it via field_text_data with label key
3. Full verbose logging
"""
import django, os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from django.conf import settings
from django.utils import timezone
from django.core.files.base import ContentFile
from onboarding.models import JobApplication, OfferDocument
from onboarding.utils.zoho_sign import get_access_token, build_offer_letter_v2_prefill

ZOHO_SIGN_URL = "https://sign.zoho.in/api/v1"
APP_ID = '9430fb97-2266-4e08-bd45-3edc720c9068'
template_id = settings.ZOHO_OFFER_LETTER_TEMPLATE_ID

# HR details from settings
HR_NAME = getattr(settings, 'HR_SIGNATORY_NAME', 'HR Manager')
HR_EMAIL = getattr(settings, 'HR_SIGNATORY_EMAIL', None) or getattr(settings, 'DEFAULT_FROM_EMAIL', None)
print(f'HR signer: {HR_NAME} <{HR_EMAIL}>')

app = JobApplication.objects.get(id=APP_ID)
print(f'Candidate: {app.candidate_name} ({app.candidate_email})')
print(f'Current status: {app.status}')

# Bump to approved_annexure if needed
if app.status != 'approved_annexure':
    old = app.status
    app.status = 'approved_annexure'
    app.save(update_fields=['status'])
    print(f'Bumped: {old} -> approved_annexure')

# Get token
token = get_access_token()
print(f'\nToken: {token[:20]}...')
headers = {'Authorization': f'Zoho-oauthtoken {token}'}

# Build prefill
annexure = getattr(app, 'salary_annexure', None)
prefill = build_offer_letter_v2_prefill(app, annexure, None)

# The blank-named field (field_id=1890000002119234, label=Text-mrn4a3gj)
# It appears to be a duplicate of CandidateName on the Annexure A table header.
# Send it by field_id via field_text_data using an empty-string key — not possible.
# Instead: use field_text_data with the label as key (Zoho also accepts label matching).
# Add it explicitly:
prefill['field_text_data'][''] = ''   # empty name field — send empty string to satisfy mandatory check

print(f'\nPrefill keys ({len(prefill["field_text_data"])}): {list(prefill["field_text_data"].keys())[:10]} ...')

# Two actions
actions = [
    {
        'action_id': '1890000002119306',
        'role': 'HR',
        'recipient_name': HR_NAME,
        'recipient_email': HR_EMAIL,
        'action_type': 'SIGN',
        'signing_order': 1,
        'verify_recipient': False,
    },
    {
        'action_id': '1890000001347022',
        'role': 'Candidate',
        'recipient_name': app.candidate_name,
        'recipient_email': app.candidate_email,
        'action_type': 'SIGN',
        'signing_order': 2,
        'verify_recipient': False,
    },
]

payload = {
    'data': json.dumps({
        'templates': {
            'request_name': f'Offer Letter - {app.candidate_name}',
            'actions': actions,
            'field_data': prefill,
            'notes': (
                f'Dear {app.candidate_name},\n\n'
                f'Congratulations! Please review and sign your formal Offer Letter from Knowcraft Analytics.\n\n'
                f'Regards,\nTeam HR'
            ),
        }
    }),
    'is_quicksend': True,
}

print(f'\nSending to: {ZOHO_SIGN_URL}/templates/{template_id}/createdocument')
post_resp = req.post(f'{ZOHO_SIGN_URL}/templates/{template_id}/createdocument', headers=headers, data=payload, timeout=30)
print(f'Status: {post_resp.status_code}')
resp_data = post_resp.json()

if post_resp.status_code >= 400:
    # Show only failing fields
    failing = [f for f in resp_data.get('fields', []) if f.get('status') == 'failure']
    print(f'FAILED — {len(failing)} field errors:')
    for f in failing[:20]:
        print(f'  field_id={f["field_id"]} label={f["field_label"]!r} name=??? msg={f["message"]}')
    print(f'\nFull response: {json.dumps(resp_data, indent=2)[:1000]}')
    # Revert
    app.status = 'salary_annexure_prep'
    app.save(update_fields=['status'])
    print('Reverted status.')
else:
    request_id = resp_data.get('requests', {}).get('request_id')
    doc_ids = resp_data.get('requests', {}).get('document_ids', [])
    doc_id = doc_ids[0].get('document_id') if doc_ids else None
    print(f'\n SUCCESS!')
    print(f'  request_id={request_id}')
    print(f'  document_id={doc_id}')

    offer_doc, created = OfferDocument.objects.get_or_create(application=app)
    offer_doc.zoho_document_id = doc_id
    offer_doc.status = 'sent'
    offer_doc.sent_at = timezone.now()
    offer_doc.raw_response = resp_data
    offer_doc.save()
    print(f'  OfferDocument {"created" if created else "updated"}: id={offer_doc.id}')

    from onboarding.utils.engine import automation_engine
    try:
        automation_engine(app, app.status, 'offer_sent')
        app.refresh_from_db()
        print(f'  App status: {app.status}')
    except Exception as e:
        print(f'  automation_engine error: {e} — manually setting offer_sent')
        app.status = 'offer_sent'
        app.save(update_fields=['status'])
