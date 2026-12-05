import django, os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from onboarding.utils.zoho_sign import get_access_token

token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}

for tid, title in [
    ('1890000001886084', 'Undertaking'),
    ('1890000002097284', 'Annexure'),
]:
    r = req.get(f'https://sign.zoho.in/api/v1/templates/{tid}', headers=headers, timeout=15)
    tpl = r.json().get('templates', {})
    print(f'=== {title} ({tid}) name={tpl.get("template_name")!r} ===')
    for a in tpl.get('actions', []):
        print(f'  action: id={a.get("action_id")} role={a.get("role")!r} type={a.get("action_type")} order={a.get("signing_order")} recipient={a.get("recipient_name")!r} <{a.get("recipient_email")}>')
        for af in a.get('fields', []):
            print(f'    action_field: label={af.get("field_label")!r} name={af.get("field_name")!r} type={af.get("field_type_name")} mand={af.get("is_mandatory")}')
    for df in tpl.get('document_fields', []):
        for fld in df.get('fields', []):
            print(f'  doc_field: page={fld.get("page_no")} id={fld.get("field_id")} type={fld.get("field_type_name")} label={fld.get("field_label")!r} name={fld.get("field_name")!r} mand={fld.get("is_mandatory")} fmt={fld.get("date_format", "")}')
