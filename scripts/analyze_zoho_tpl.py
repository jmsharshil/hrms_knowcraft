import django, os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from django.conf import settings
from onboarding.utils.zoho_sign import get_access_token
from onboarding.models import OfferDocument

with open('scripts/zoho_tpl_debug.json', 'r', encoding='utf-8') as f:
    tpl = json.load(f).get('templates', {})

print('=== OFFER TEMPLATE DOCUMENT FIELDS SUMMARY ===')
for df in tpl.get('document_fields', []):
    print(f'Document {df.get("document_id")}: {len(df.get("fields", []))} fields')
    for i, fld in enumerate(df.get('fields', []), 1):
        print(
            f'  {i:2d}. page={fld.get("page_no")} id={fld.get("field_id")} '
            f'cat={fld.get("field_category")} type={fld.get("field_type_name")} '
            f'label={fld.get("field_label")!r} name={fld.get("field_name")!r} '
            f'mand={fld.get("is_mandatory")} fmt={fld.get("date_format", "")}'
        )

print('\n=== OFFER TEMPLATE ACTIONS SUMMARY ===')
for a in tpl.get('actions', []):
    print(f'  action_id={a.get("action_id")} role={a.get("role")!r} type={a.get("action_type")} order={a.get("signing_order")} recipient={a.get("recipient_name")!r} <{a.get("recipient_email")}>')
    for af in a.get('fields', []):
        print(f'     action_field: page={af.get("page_no")} id={af.get("field_id")} cat={af.get("field_category")} type={af.get("field_type_name")} label={af.get("field_label")!r} name={af.get("field_name")!r} mand={af.get("is_mandatory")}')

print('\n=== HISTORICAL OfferDocument raw_response CHECK ===')
for od in OfferDocument.objects.order_by('-created_at')[:10]:
    rr = od.raw_response or {}
    req_obj = rr.get('requests', {}) if isinstance(rr, dict) else {}
    tid = req_obj.get('template_id') or rr.get('template_id')
    req_id = req_obj.get('request_id')
    req_name = req_obj.get('request_name')
    actions = req_obj.get('actions', [])
    print(f'  od={od.id} status={od.status} zoho_doc={od.zoho_document_id} req_id={req_id} tpl_id={tid} name={req_name!r} actions={len(actions)}')
