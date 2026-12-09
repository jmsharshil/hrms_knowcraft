import os, sys, json
sys.path.insert(0, r'c:\Users\Admin\OneDrive - JMS Advisory Services Private Limited\Desktop\hrms_knowcraft')

# Check text inside scripts/test_zoho_draft.pdf
for mod in ('fitz', 'pypdf', 'PyPDF2', 'pdfplumber'):
    try:
        __import__(mod)
        print(f'Available PDF lib: {mod}')
    except ImportError:
        pass

try:
    import fitz
    doc = fitz.open('scripts/test_zoho_draft.pdf')
    print(f'PDF pages: {len(doc)}')
    for i, page in enumerate(doc):
        txt = page.get_text().strip()
        print(f'--- Page {i+1} (first 400 chars) ---')
        print(txt[:400])
except Exception as e:
    print('fitz error:', e)
    try:
        from pypdf import PdfReader
        r = PdfReader('scripts/test_zoho_draft.pdf')
        print(f'PDF pages (pypdf): {len(r.pages)}')
        for i, p in enumerate(r.pages):
            print(f'--- Page {i+1} (first 400 chars) ---')
            print(p.extract_text()[:400])
    except Exception as e2:
        print('pypdf error:', e2)
