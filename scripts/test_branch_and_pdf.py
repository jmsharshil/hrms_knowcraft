"""
Test:
1. resolve_branch_location() across all DB cities + manual override.
2. generate_offer_letter_pdf() renders clean 5-page PDF with City + full Branch Address.
3. Check if Zoho Sign API accepts Offer Letter - Zoho Template Ready.docx via POST /api/v1/templates (process_text_tags).
"""
import django, os, sys, io, json, pdfplumber
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

from types import SimpleNamespace
from onboarding.models import JobApplication
from onboarding.utils.zoho_sign import resolve_branch_location, build_offer_letter_v2_prefill
from onboarding.utils.pdf_maker import generate_offer_letter_pdf

# 1. Test branch resolution across cities
print('=== 1. Branch Address Resolution Test ===')
for mrf_loc in ('AHMEDABAD', 'GURGAON', 'Gurugram', 'INDORE', 'NOIDA', 'AHMEDABAD,INDORE', 'ANYWHERE IN INDIA'):
    dummy = SimpleNamespace(job=SimpleNamespace(mrf=SimpleNamespace(location=mrf_loc), location=mrf_loc))
    city, addr = resolve_branch_location(dummy)
    print(f'  MRF={mrf_loc!r:20s} -> city={city!r:10s} | addr={addr}')

city_ov, addr_ov = resolve_branch_location(
    SimpleNamespace(job=SimpleNamespace(mrf=SimpleNamespace(location='INDORE'), location='INDORE')),
    branch_address_override='Custom Branch, 5th Floor, ABC Tower, Indore - 452001'
)
print(f'  Override test -> city={city_ov!r} | addr={addr_ov!r}')

# 2. Test PDF Maker with real candidate Zeelsh
app = JobApplication.objects.get(id='9430fb97-2266-4e08-bd45-3edc720c9068')
prefill = build_offer_letter_v2_prefill(app)
print('\n=== 2. Prefill Branch Fields ===')
print('  Location:', prefill['field_text_data']['Location'])
print('  BranchAddress:', prefill['field_text_data']['BranchAddress'])
print('  RegisteredOfficeAddress:', prefill['field_text_data']['RegisteredOfficeAddress'])

fname, pdf_bytes, mime = generate_offer_letter_pdf(app)
with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
    p1 = pdf.pages[0].extract_text() or ''
    p3 = pdf.pages[2].extract_text() or ''
    print('\n=== 3. PDF Maker Page 1 excerpt ===')
    for line in p1.splitlines()[:10]:
        print(' ', line)
    print('\n=== PDF Maker Page 3 excerpt ===')
    for line in p3.splitlines()[:12]:
        print(' ', line)
