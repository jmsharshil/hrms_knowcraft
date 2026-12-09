import zipfile, xml.etree.ElementTree as ET

NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}

def dump_docx_text(path):
    print(f'=== {path} ===')
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read('word/document.xml'))
    for idx, p in enumerate(root.findall('.//w:body/w:p', NS)):
        txt = ''.join(t.text or '' for t in p.findall('.//w:t', NS))
        if txt.strip():
            print(f'  P{idx}: {txt}')
    for tidx, tbl in enumerate(root.findall('.//w:body/w:tbl', NS)):
        print(f'  [Table {tidx}: {len(tbl.findall("w:tr", NS))} rows]')
        for ridx, tr in enumerate(tbl.findall('w:tr', NS)[:12]):
            cells = [''.join(t.text or '' for t in tc.findall('.//w:t', NS)).strip() for tc in tr.findall('w:tc', NS)]
            print(f'    R{ridx}: {cells}')

dump_docx_text('Offer Letter.docx')
print()
dump_docx_text('Offer Letter - Zoho Template Ready.docx')
