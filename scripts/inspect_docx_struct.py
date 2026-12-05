from docx import Document

doc = Document("Offer Letter.docx")
print(f"Paragraphs: {len(doc.paragraphs)} | Tables: {len(doc.tables)}")
for i, p in enumerate(doc.paragraphs):
    if p.text.strip() or i in (36, 37, 38, 39):
        print(f"P{i:02d}: {p.text!r}")
for ti, tbl in enumerate(doc.tables):
    print(f"\nTable {ti}: {len(tbl.rows)}x{len(tbl.columns)}")
    for ri, r in enumerate(tbl.rows):
        print(f"  R{ri:02d}: {[c.text.strip() for c in r.cells]}")
