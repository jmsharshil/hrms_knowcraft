import django, os, sys
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

from onboarding.models import JobApplication, SalaryAnnexure, OfferDocument

print('JobApplication total:', JobApplication.objects.count())
print('SalaryAnnexure total:', SalaryAnnexure.objects.count())
print('OfferDocument total:', OfferDocument.objects.count())
for s in ('offer_sent', 'salary_annexure_sent', 'salary_annexure_prep', 'approved_annexure'):
    print(f'status={s}:', JobApplication.objects.filter(status=s).count())
