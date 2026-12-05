import django, os, sys
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrms_knowcraft.settings')
django.setup()

import io, pdfplumber
from onboarding.models import OfferDocument

od = OfferDocument.objects.get(id='a5e937e9-975d-4774-8606-d326b8907c58')
pdf_bytes = od.signed_file.read()
with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
    for i, page in enumerate(pdf.pages):
        print(f'=== Page {i+1} ===')
        print(page.extract_text() or '(empty)')
