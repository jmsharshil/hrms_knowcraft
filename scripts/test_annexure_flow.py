"""
Test the full salary annexure flow on real candidates.
Run from project root:  python scripts/test_annexure_flow.py
"""
import sys, os, json, shutil
sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "hrms_knowcraft.settings")

import django
django.setup()

from onboarding.models import JobApplication, SalaryAnnexure
from onboarding.utils.pdf_maker import generate_salary_annexure_pdf

DESKTOP = os.path.join(os.path.expanduser("~"), "OneDrive - JMS Advisory Services Private Limited", "Desktop")

print("=" * 60)
print("STEP 1 — Find candidates with SalaryAnnexure records")
print("=" * 60)

apps = (
    JobApplication.objects
    .filter(salary_annexure__isnull=False)
    .select_related("salary_annexure", "job", "job__department", "job__designation")
    .order_by("-created_at")[:10]
)

if not apps:
    print("❌  No candidates found with SalaryAnnexure records.")
    sys.exit(1)

target = None
for app in apps:
    ann = app.salary_annexure
    print(f"  ID={app.id:<6}  Name={app.candidate_name:<30}  Status={app.status}")
    print(f"           CTC={ann.ctc_annual}  Basic={ann.basic_da}  Desig={ann.designation}")
    if target is None and ann.ctc_annual:
        target = (app, ann)

if target is None:
    print("❌  All annexures have no CTC. Picking first anyway.")
    target = (apps[0], apps[0].salary_annexure)

app, ann = target

print()
print("=" * 60)
print(f"STEP 2 — Generate PDF for: {app.candidate_name} (ID={app.id})")
print("=" * 60)

try:
    filename, pdf_bytes, mime = generate_salary_annexure_pdf(ann)
    print(f"✅  PDF generated: {filename}  ({len(pdf_bytes):,} bytes)")
except Exception as e:
    import traceback
    print(f"❌  PDF generation failed: {e}")
    traceback.print_exc()
    sys.exit(1)

# Save to Desktop for inspection
dest = os.path.join(DESKTOP, f"TEST_ANNEXURE_{app.id}.pdf")
with open(dest, "wb") as f:
    f.write(pdf_bytes)
print(f"✅  Saved to Desktop: TEST_ANNEXURE_{app.id}.pdf")

print()
print("=" * 60)
print("STEP 3 — Test Zoho OAuth token")
print("=" * 60)

try:
    from onboarding.utils.zoho_sign import get_access_token
    token = get_access_token()
    if token:
        print(f"✅  Zoho access token obtained: {token[:20]}...")
    else:
        print("❌  get_access_token() returned None/empty")
except Exception as e:
    import traceback
    print(f"❌  Zoho OAuth failed: {e}")
    traceback.print_exc()

print()
print("=" * 60)
print("STEP 4 — Check template IDs in settings")
print("=" * 60)
from django.conf import settings
annexure_tmpl = getattr(settings, "ZOHO_SALARY_ANNEXURE_TEMPLATE_ID", "")
offer_tmpl = getattr(settings, "ZOHO_OFFER_LETTER_TEMPLATE_ID", "")
undertaking_tmpl = getattr(settings, "ZOHO_UNDERTAKING_TEMPLATE_ID", "")

print(f"  ZOHO_SALARY_ANNEXURE_TEMPLATE_ID = '{annexure_tmpl}' {'✅' if annexure_tmpl else '❌ EMPTY - must upload template to Zoho Sign first'}")
print(f"  ZOHO_OFFER_LETTER_TEMPLATE_ID    = '{offer_tmpl}' {'✅' if offer_tmpl else '❌ EMPTY - must upload template to Zoho Sign first'}")
print(f"  ZOHO_UNDERTAKING_TEMPLATE_ID     = '{undertaking_tmpl}' {'✅' if undertaking_tmpl else '❌ EMPTY'}")

print()
print("=" * 60)
print("STEP 5 — Test send_salary_annexure_v2_zoho (PDF fallback if no template)")
print("=" * 60)

try:
    from onboarding.utils.zoho_sign import send_salary_annexure_v2_zoho
    result = send_salary_annexure_v2_zoho(app, ann)
    print(f"✅  Result: {json.dumps(result, indent=2, default=str)}")
except Exception as e:
    import traceback
    print(f"❌  send_salary_annexure_v2_zoho failed: {e}")
    traceback.print_exc()

print()
print("=" * 60)
print("DONE")
print("=" * 60)
