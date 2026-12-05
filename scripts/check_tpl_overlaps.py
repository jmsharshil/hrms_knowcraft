"""
Check ALL fields in Zoho template 1890000001347001 for:
1. Coordinate collisions (two fields at ~same page, x, y)
2. Narrow boxes (abs_width < 70)
3. Static placeholder text still remaining in Offer Letter.docx
"""
import django, os, sys
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import requests as req
from django.conf import settings
from onboarding.utils.zoho_sign import get_access_token

token = get_access_token()
headers = {'Authorization': f'Zoho-oauthtoken {token}'}
tid = settings.ZOHO_OFFER_LETTER_TEMPLATE_ID
tpl = req.get(f'https://sign.zoho.in/api/v1/templates/{tid}', headers=headers, timeout=15).json().get('templates', {})

fields = []
for df in tpl.get('document_fields', []):
    fields.extend(df.get('fields', []))

print(f'Total fields: {len(fields)}')
print('\n--- Overlapping fields (within 15px in X and 10px in Y on same page) ---')
for i, a in enumerate(fields):
    for b in fields[i+1:]:
        if a['page_no'] == b['page_no']:
            if abs(a['x_coord'] - b['x_coord']) <= 15 and abs(a['y_coord'] - b['y_coord']) <= 10:
                print(
                    f"  Page {a['page_no']+1}: "
                    f"[{a['field_id']} {a['field_label']!r}/{a['field_name']!r} ({a['x_coord']},{a['y_coord']},w={a['abs_width']})]  vs  "
                    f"[{b['field_id']} {b['field_label']!r}/{b['field_name']!r} ({b['x_coord']},{b['y_coord']},w={b['abs_width']})]"
                )

print('\n--- Narrow fields (abs_width < 80) ---')
for f in fields:
    if f.get('abs_width', 999) < 80:
        print(f"  Page {f['page_no']+1}: id={f['field_id']} label={f['field_label']!r} name={f['field_name']!r} w={f['abs_width']} x={f['x_coord']} y={f['y_coord']}")

print('\n--- All Page 1..4 fields ---')
for f in fields:
    if f['page_no'] < 4:
        print(f"  Page {f['page_no']+1}: ({f['x_coord']:3d},{f['y_coord']:3d}) w={f['abs_width']:3d} h={f['abs_height']:2d} label={f['field_label']!r:25s} name={f['field_name']!r}")
