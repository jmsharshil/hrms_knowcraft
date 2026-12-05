"""
Patch Zoho Sign Offer Letter template:
1. Delete duplicate 'Job title-mlq4z3iy' field (1890000002119296) that overlaps 'DesignationDepartment'
2. Widen 'Location' field (1890000002119231) from w=53 to w=140
3. Widen 'JoiningDate' field (1890000002119298) to w=130 and re-label to avoid base-PDF static text overlap

Usage:
    python scripts/patch_offer_template_fields.py
"""
import os, sys, json, django

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "hrms_knowcraft.settings")
django.setup()

from django.conf import settings
from onboarding.utils.zoho_sign import get_access_token
import requests

ZOHO_SIGN_URL = "https://sign.zoho.in/api/v1"
TEMPLATE_ID = getattr(settings, "ZOHO_OFFER_LETTER_TEMPLATE_ID", "1890000001347001")
DOCUMENT_ID = "1890000001347002"

# Fields to work on (from inspection)
DUPLICATE_FIELD_ID = "1890000002119296"  # 'Job title-mlq4z3iy' / Designation — overlaps DesignationDepartment
LOCATION_FIELD_ID  = "1890000002119231"  # 'Location' w=53 → widen
JOINING_FIELD_ID   = "1890000002119298"  # 'JoiningDate' w=89 → widen

def patch_field(token, field_id, patch_data):
    """PATCH a single template field."""
    url = f"{ZOHO_SIGN_URL}/templates/{TEMPLATE_ID}/fields/{field_id}"
    headers = {
        "Authorization": f"Zoho-oauthtoken {token}",
        "Content-Type": "application/json",
    }
    resp = requests.patch(url, headers=headers, json=patch_data, timeout=30)
    return resp.status_code, resp.json()

def delete_field(token, field_id):
    """DELETE a single template field."""
    url = f"{ZOHO_SIGN_URL}/templates/{TEMPLATE_ID}/fields/{field_id}"
    headers = {"Authorization": f"Zoho-oauthtoken {token}"}
    resp = requests.delete(url, headers=headers, timeout=30)
    try:
        return resp.status_code, resp.json()
    except Exception:
        return resp.status_code, resp.text

def update_template_fields(token):
    """
    Update template via PUT /templates/{id} with all document_fields.
    This is the recommended way to update multiple fields at once.
    """
    with open("scripts/offer_template_full.json") as f:
        full = json.load(f)
    
    tpl = full.get("templates", {})
    doc_fields_list = tpl.get("document_fields", [])
    if not doc_fields_list:
        print("No document_fields found")
        return
    
    fields = doc_fields_list[0].get("fields", [])
    
    # Modify fields in-place
    new_fields = []
    for f in fields:
        fid = f.get("field_id")
        
        # Skip the duplicate Designation field
        if fid == DUPLICATE_FIELD_ID:
            print(f"  → REMOVING field {fid} ('{f.get('field_label')}')")
            continue
        
        # Widen Location field
        if fid == LOCATION_FIELD_ID:
            print(f"  → Widening Location from w={f.get('abs_width')} to w=140")
            f = dict(f)
            f["abs_width"] = 140
        
        # Widen JoiningDate field
        if fid == JOINING_FIELD_ID:
            print(f"  → Widening JoiningDate from w={f.get('abs_width')} to w=130")
            f = dict(f)
            f["abs_width"] = 130
        
        new_fields.append(f)
    
    # Strip keys that Zoho PUT /templates rejects
    ALLOWED_FIELD_KEYS = {
        "field_id", "field_type_name", "field_category", "field_label", "field_name",
        "is_mandatory", "page_no", "document_id", "x_coord", "y_value",
        "abs_width", "abs_height", "default_value", "description", "action_id",
        "is_draggable", "date_format", "field_type_id",
    }
    cleaned_fields = []
    for f in new_fields:
        cleaned = {k: v for k, v in f.items() if k in ALLOWED_FIELD_KEYS}
        cleaned_fields.append(cleaned)

    # Build update payload
    payload = {
        "templates": {
            "document_fields": [
                {
                    "document_id": DOCUMENT_ID,
                    "fields": cleaned_fields,
                }
            ]
        }
    }
    
    url = f"{ZOHO_SIGN_URL}/templates/{TEMPLATE_ID}"
    headers = {
        "Authorization": f"Zoho-oauthtoken {token}",
        "Content-Type": "application/json",
    }
    
    # Zoho Sign Templates API uses PUT (not PATCH) for updates
    resp = requests.put(url, headers=headers, json=payload, timeout=60)
    print(f"\nPUT status: {resp.status_code}")
    try:
        result = resp.json()
        print(json.dumps(result, indent=2)[:1000])
    except Exception:
        print(resp.text[:500])
    return resp.status_code


def main():
    token = get_access_token()
    print(f"Got access token: {token[:20]}...")
    print("\nPatching template fields...")
    update_template_fields(token)


if __name__ == "__main__":
    main()
