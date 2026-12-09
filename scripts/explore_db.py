"""
Explore the database — find candidates, their statuses, and what documents exist.
Run from project root:  python scripts/explore_db.py
"""
import sys, os
sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "hrms_knowcraft.settings")
import django
django.setup()

from onboarding.models import JobApplication, SalaryAnnexure, OfferDocument
from django.db.models import Count

print("=" * 60)
print("DB EXPLORATION")
print("=" * 60)

total_apps = JobApplication.objects.count()
total_annexures = SalaryAnnexure.objects.count()
print(f"  JobApplication total: {total_apps}")
print(f"  SalaryAnnexure total: {total_annexures}")

try:
    total_offers = OfferDocument.objects.count()
    print(f"  OfferDocument total: {total_offers}")
except Exception as e:
    print(f"  OfferDocument: {e}")

print()
print("Recent JobApplications (last 10):")
apps = JobApplication.objects.order_by("-created_at")[:10]
for app in apps:
    print(f"  ID={str(app.id):<38}  Name={app.candidate_name:<25}  Status={app.status}")

print()
print("Distinct statuses in JobApplication:")
statuses = JobApplication.objects.values("status").annotate(cnt=Count("id")).order_by("-cnt")
for s in statuses:
    print(f"  {str(s['status'])!r:<40}  count={s['cnt']}")

print()
print("OfferDocument records (last 5):")
try:
    offers = OfferDocument.objects.select_related("candidate").order_by("-created_at")[:5]
    for o in offers:
        print(f"  ID={o.id}  CandidateID={o.candidate_id}  "
              f"Name={getattr(o.candidate, 'candidate_name', 'N/A'):<25}  "
              f"Status={getattr(o, 'status', 'N/A')}")
    if not offers:
        print("  NONE FOUND")
except Exception as e:
    import traceback
    print(f"  Error: {e}")
    traceback.print_exc()

print()
print("SalaryAnnexure model fields:")
ann_fields = [f.name for f in SalaryAnnexure._meta.get_fields()]
print(f"  {ann_fields}")
