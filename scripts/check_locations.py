import django, os, sys
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

from slots.models import InterviewLocation
from onboarding.models import OnboardingForm

print('=== InterviewLocation records ===')
for loc in InterviewLocation.objects.all():
    print(f'id={loc.id} | name={loc.name!r} | city={loc.city!r} | full={loc.full_address!r}')
if not InterviewLocation.objects.exists():
    print('  (none)')

print('\n=== OnboardingForm center_office_location values ===')
print(list(OnboardingForm.objects.values_list('center_office_location', flat=True).distinct()))
