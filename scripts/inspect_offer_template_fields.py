"""
Inspect Zoho Sign Offer Letter template fields to identify overlapping positions.
Outputs field names, labels, page number, x/y/width/height for the first 2 pages.

Usage:
    python scripts/inspect_offer_template_fields.py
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

def main():
    token = get_access_token()
    headers = {"Authorization": f"Zoho-oauthtoken {token}"}

    # Fetch template details
    url = f"{ZOHO_SIGN_URL}/templates/{TEMPLATE_ID}"
    resp = requests.get(url, headers=headers, timeout=30)
    print(f"Status: {resp.status_code}")
    data = resp.json()

    if resp.status_code != 200:
        print("Error:", json.dumps(data, indent=2))
        return

    # Save full response for inspection
    with open("scripts/offer_template_full.json", "w") as f:
        json.dump(data, f, indent=2)
    print("Full response saved to scripts/offer_template_full.json")

    # Print template summary
    tpl = data.get("templates", {})
    print(f"\nTemplate: {tpl.get('template_name')} (ID: {tpl.get('template_id')})")
    print(f"Document count: {len(tpl.get('document_ids', []))}")

    # Print all document fields (page 1 and 2)
    docs = tpl.get("document_ids", [])
    for doc in docs:
        doc_id = doc.get("document_id")
        doc_name = doc.get("document_name", "")
        fields = doc.get("fields", [])
        print(f"\n--- Document: {doc_name} (id={doc_id}), {len(fields)} fields ---")
        # Sort by page then y-position
        sorted_fields = sorted(fields, key=lambda f: (f.get("page_no", 0), f.get("y_coord", 0)))
        for f in sorted_fields:
            pg = f.get("page_no", "?")
            if pg > 2:
                continue  # only page 1-2 for the overlap area
            label = f.get("field_label", "")
            name = f.get("field_name", "")
            x = f.get("x_coord", 0)
            y = f.get("y_coord", 0)
            w = f.get("field_width", 0)
            h = f.get("field_height", 0)
            ftype = f.get("field_type_name", "")
            print(f"  P{pg} | {ftype:20s} | label={label!r:40s} | name={name!r:35s} | x={x:5.1f} y={y:5.1f} w={w:5.1f} h={h:5.1f}")

if __name__ == "__main__":
    main()
