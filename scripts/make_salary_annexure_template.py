"""
Creates a standalone Zoho Sign template-ready Salary Annexure document
matching ANNEXURE.pdf (3 pages: Annexure A, Notes & FBP Table I, FBP Notes)
saved as 'Salary Annexure - Zoho Template Ready.docx'.

Uses Zoho Sign's official Text Tag syntax:
  - {{TF:PF:FieldName*}}  -> Mandatory Prefill Text Field (Sender / API fills via field_text_data)
  - {{TF:PF:FieldName}}   -> Optional Prefill Text Field
  - {{S:R1*}}             -> Candidate Signature (Recipient 1)
  - {{SD:R1*}}            -> Candidate Sign Date (Recipient 1)

Every FieldName matches build_salary_annexure_v2_prefill() in onboarding/utils/zoho_sign.py.
"""

import re
from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

OUT_PATH = "Salary Annexure - Zoho Template Ready.docx"

NAVY = "163B63"
GREY = "D9D9D9"
WHITE = "FFFFFF"
BLACK_RGB = RGBColor(0x00, 0x00, 0x00)
WHITE_RGB = RGBColor(0xFF, 0xFF, 0xFF)


# ─── XML Styling Helpers ──────────────────────────────────────────────────────

def set_cell_shading(cell, fill_hex):
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shd)


def set_cell_borders(cell, top="single", bottom="single", left="single", right="single", sz="4", color="000000"):
    tcPr = cell._tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for edge, val in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        el = OxmlElement(f"w:{edge}")
        if val == "none":
            el.set(qn("w:val"), "none")
        else:
            el.set(qn("w:val"), val)
            el.set(qn("w:sz"), sz)
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), color)
        borders.append(el)
    tcPr.append(borders)


def set_cell_margins(cell, top=60, bottom=60, left=100, right=100):
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def set_col_widths(table, widths_inches):
    table.autofit = False
    for row in table.rows:
        for idx, width in enumerate(widths_inches):
            row.cells[idx].width = Inches(width)


def style_cell(
    cell,
    text,
    bold=False,
    underline=False,
    size_pt=9.5,
    color_rgb=BLACK_RGB,
    align=WD_ALIGN_PARAGRAPH.LEFT,
    fill_hex=None,
    borders=None,
    v_align=WD_ALIGN_VERTICAL.CENTER,
):
    cell.vertical_alignment = v_align
    set_cell_margins(cell, top=55, bottom=55, left=90, right=90)
    if fill_hex:
        set_cell_shading(cell, fill_hex)
    if borders is None:
        set_cell_borders(cell)
    else:
        set_cell_borders(cell, **borders)

    p = cell.paragraphs[0]
    p.alignment = align
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.1
    run = p.add_run(text)
    run.font.name = "Calibri"
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.underline = underline
    run.font.color.rgb = color_rgb


def add_spacer(doc, pt=8):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(pt)
    p.paragraph_format.line_spacing = 1.0


def add_note_para(doc, text, space_after=4, bold=False):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.15
    r = p.add_run(text)
    r.font.name = "Calibri"
    r.font.size = Pt(9.5)
    r.bold = bold
    return p


def add_numbered_note(doc, num_prefix, body_text, space_after=4):
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.35)
    p.paragraph_format.first_line_indent = Inches(-0.2)
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.15
    r = p.add_run(f"{num_prefix}  {body_text}")
    r.font.name = "Calibri"
    r.font.size = Pt(9.5)
    return p


# ─── Document Builder ─────────────────────────────────────────────────────────

def main():
    doc = Document()

    # A4 page setup (8.27 x 11.69 in), usable width = 6.97 in
    sec = doc.sections[0]
    sec.page_width = Inches(8.27)
    sec.page_height = Inches(11.69)
    sec.top_margin = Inches(0.55)
    sec.bottom_margin = Inches(0.5)
    sec.left_margin = Inches(0.65)
    sec.right_margin = Inches(0.65)

    # Column layout summing to 6.97 inches:
    # Category = 1.35", Description = 2.72", Monthly = 1.45", Annual = 1.45"
    # 1.45" width with 5.5pt font guarantees zero wrapping on all {{TF:PF:...}} tags.
    W = [1.35, 2.72, 1.45, 1.45]

    # ══════════════════════════════════════════════════════════════════════════
    # PAGE 1: ANNEXURE - A & Compensation Tables (Sections A, B, C, D, E)
    # ══════════════════════════════════════════════════════════════════════════

    # ── Table 1: Header + Employee Details + Section A ──
    t1 = doc.add_table(rows=8, cols=4)
    t1.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_col_widths(t1, W)

    # Row 0: ANNEXURE - A
    c = t1.cell(0, 0).merge(t1.cell(0, 3))
    style_cell(c, "ANNEXURE \u2013 A", bold=True, size_pt=10.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    # Row 1: Compensation & Benefits Statement*
    c = t1.cell(1, 0).merge(t1.cell(1, 3))
    style_cell(c, "Compensation & Benefits Statement*", bold=True, underline=True, size_pt=10, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    # Rows 2-3: Employee Details
    c_emp = t1.cell(2, 0).merge(t1.cell(3, 0))
    style_cell(c_emp, "Employee Details", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)

    style_cell(t1.cell(2, 1), "Name:", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    c_name = t1.cell(2, 2).merge(t1.cell(2, 3))
    style_cell(c_name, "{{TF:PF:EmployeeName*}}", bold=True, size_pt=8.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    style_cell(t1.cell(3, 1), "Designation:", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    c_desig = t1.cell(3, 2).merge(t1.cell(3, 3))
    style_cell(c_desig, "{{TF:PF:Designation*}}", bold=True, size_pt=8.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    # Row 4: Section A header
    c_a_hdr = t1.cell(4, 0).merge(t1.cell(4, 1))
    style_cell(c_a_hdr, "A. Fixed Pay Components", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)
    style_cell(t1.cell(4, 2), "Monthly Amount", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)
    style_cell(t1.cell(4, 3), "Annual Amount", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)

    # Rows 5-6: Fixed Pay Components
    c_fp = t1.cell(5, 0).merge(t1.cell(6, 0))
    style_cell(c_fp, "Fixed Pay\nComponents", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)

    style_cell(t1.cell(5, 1), "Basic Salary (Incl. DA)", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t1.cell(5, 2), "{{TF:PF:BasicSalaryMonthly*}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t1.cell(5, 3), "{{TF:PF:BasicSalaryAnnual*}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    style_cell(t1.cell(6, 1), "Flexible Benefit Plan (FBP) (Table I)", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t1.cell(6, 2), "{{TF:PF:FBPMonthly}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t1.cell(6, 3), "{{TF:PF:FBPAnnual}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    # Row 7: Gross Fixed Compensation (A)
    c_ga = t1.cell(7, 0).merge(t1.cell(7, 1))
    style_cell(c_ga, "Gross Fixed Compensation (A)", bold=True, size_pt=9.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t1.cell(7, 2), "{{TF:PF:GrossFixedMonthly*}}", bold=True, size_pt=5.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t1.cell(7, 3), "{{TF:PF:GrossFixedAnnual*}}", bold=True, size_pt=5.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    add_spacer(doc, pt=8)

    # ── Table 2: Section B (Statutory Employer Contributions) & Section C ──
    t2 = doc.add_table(rows=5, cols=4)
    t2.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_col_widths(t2, W)

    c_b_hdr = t2.cell(0, 0).merge(t2.cell(0, 1))
    style_cell(c_b_hdr, "B. Statutory Employer Contributions", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)
    no_top_right = {"top": "none", "right": "none", "bottom": "single", "left": "none"}
    style_cell(t2.cell(0, 2), "", borders={"top": "none", "right": "none", "bottom": "single", "left": "single"})
    style_cell(t2.cell(0, 3), "", borders=no_top_right)

    c_stat = t2.cell(1, 0).merge(t2.cell(2, 0))
    style_cell(c_stat, "Statutory Employer\nContributions", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)

    style_cell(t2.cell(1, 1), "Employer PF", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t2.cell(1, 2), "{{TF:PF:EmployerPFMonthly}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t2.cell(1, 3), "{{TF:PF:EmployerPFAnnual}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    style_cell(t2.cell(2, 1), "Employer ESIC", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t2.cell(2, 2), "{{TF:PF:EmployerESICMonthly}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t2.cell(2, 3), "{{TF:PF:EmployerESICAnnual}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    c_b_tot = t2.cell(3, 0).merge(t2.cell(3, 1))
    style_cell(c_b_tot, "Total Statutory Employer Contributions (B)", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t2.cell(3, 2), "{{TF:PF:TotalStatutoryMonthly}}", bold=True, size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t2.cell(3, 3), "{{TF:PF:TotalStatutoryAnnual}}", bold=True, size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    c_c = t2.cell(4, 0).merge(t2.cell(4, 1))
    style_cell(c_c, "C. Total Fixed Compensation (C = A+B)", bold=True, size_pt=9.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t2.cell(4, 2), "{{TF:PF:TotalFixedMonthly*}}", bold=True, size_pt=5.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t2.cell(4, 3), "{{TF:PF:TotalFixedAnnual*}}", bold=True, size_pt=5.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    add_spacer(doc, pt=8)

    # ── Table 3: Section D (Variable Pay & Employee Benefits) ──
    t3 = doc.add_table(rows=5, cols=4)
    t3.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_col_widths(t3, W)

    c_d_hdr = t3.cell(0, 0).merge(t3.cell(0, 1))
    style_cell(c_d_hdr, "D. VARIABLE PAY & EMPLOYEE BENEFITS", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)
    style_cell(t3.cell(0, 2), "", borders={"top": "none", "right": "none", "bottom": "single", "left": "single"})
    style_cell(t3.cell(0, 3), "", borders=no_top_right)

    c_var = t3.cell(1, 0).merge(t3.cell(3, 0))
    style_cell(c_var, "Variable Pay &\nEmployee Benefits", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)

    style_cell(t3.cell(1, 1), "Insurance", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t3.cell(1, 2), "{{TF:PF:InsuranceMonthly}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t3.cell(1, 3), "{{TF:PF:InsuranceAnnual}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    style_cell(t3.cell(2, 1), "Variable Pay", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t3.cell(2, 2), "{{TF:PF:VariablePayMonthly}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t3.cell(2, 3), "{{TF:PF:VariablePayAnnual}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    style_cell(t3.cell(3, 1), "Gratuity", size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t3.cell(3, 2), "{{TF:PF:GratuityMonthly}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t3.cell(3, 3), "{{TF:PF:GratuityAnnual}}", size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    c_d_tot = t3.cell(4, 0).merge(t3.cell(4, 1))
    style_cell(c_d_tot, "Total Variable Pay & Employee Benefits (D)", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t3.cell(4, 2), "{{TF:PF:TotalVariableMonthly}}", bold=True, size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t3.cell(4, 3), "{{TF:PF:TotalVariableAnnual}}", bold=True, size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    add_spacer(doc, pt=8)

    # ── Table 4: Total CTC (E = C + D) ──
    t4 = doc.add_table(rows=1, cols=4)
    t4.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_col_widths(t4, W)

    c_e = t4.cell(0, 0).merge(t4.cell(0, 1))
    style_cell(c_e, "Total Cost to the Company (E = C+D)", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
    style_cell(t4.cell(0, 2), "{{TF:PF:CTCMonthly*}}", bold=True, size_pt=5.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t4.cell(0, 3), "{{TF:PF:CTCAnnual*}}", bold=True, size_pt=5.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    add_spacer(doc, pt=10)

    # ── Notes 1-3 (Page 1) ──
    add_note_para(doc, "Notes:", space_after=6, bold=True)
    add_numbered_note(doc, "1.", "Gratuity is indicative in nature and payable subject to eligibility under applicable laws.", space_after=5)
    add_numbered_note(doc, "2.", "TDS will be computed as per the income tax rule.", space_after=5)
    add_numbered_note(doc, "3.", "All other terms and conditions of employment remain the same.", space_after=4)

    # ══════════════════════════════════════════════════════════════════════════
    # PAGE 2: Notes 4-9 & Table I (Flexible Benefit Plan Structure)
    # ══════════════════════════════════════════════════════════════════════════
    doc.add_page_break()

    add_numbered_note(
        doc, "4.",
        "Variable Pay is discretionary in nature and shall be payable subject to individual performance, Company performance, "
        "and applicable Company policies. Variable Pay will be released to those Crafters who are active Crafter "
        "(i.e., not resigned and not serving notice period).",
        space_after=5,
    )
    add_numbered_note(doc, "5.", "The retention benefits will be provided as per policy as communicated by HR from time to time.", space_after=5)
    add_numbered_note(doc, "6.", "The Company reserves the right to revise or restructure compensation components and policies based on business or legal requirements.", space_after=5)
    add_numbered_note(doc, "7.", "This letter is confidential and should be read along with the appointment letter and Company HR policies.", space_after=5)
    add_numbered_note(doc, "8.", "This compensation structure does not guarantee continued employment or a fixed duration of employment.", space_after=10)

    p_hdr = doc.add_paragraph()
    p_hdr.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_hdr.paragraph_format.space_before = Pt(4)
    p_hdr.paragraph_format.space_after = Pt(8)
    r_hdr = p_hdr.add_run("Break up of Flexible Compensation")
    r_hdr.font.name = "Calibri"
    r_hdr.font.size = Pt(10)
    r_hdr.bold = True

    add_note_para(
        doc,
        "Along with your Basic Salary and Provident Fund (PF), the following components are available in a way best suited for availing tax benefits.",
        space_after=10,
    )

    # ── Table I: FBP Structure ──
    fbp_rows = [
        ("House Rent Allowance",         "{{TF:PF:HRAMonthly}}",                 "{{TF:PF:HRAAnnual}}"),
        ("Children Education Allowance", "{{TF:PF:ChildrenEducationMonthly}}",   "{{TF:PF:ChildrenEducationAnnual}}"),
        ("Internet Allowance",           "{{TF:PF:InternetAllowanceMonthly}}",   "{{TF:PF:InternetAllowanceAnnual}}"),
        ("Leave Travel Allowance",       "{{TF:PF:LeaveTravelAllowanceMonthly}}","{{TF:PF:LeaveTravelAllowanceAnnual}}"),
        ("Meal Coupon",                  "{{TF:PF:MealCouponMonthly}}",          "{{TF:PF:MealCouponAnnual}}"),
        ("Conveyance Allowance",         "{{TF:PF:ConveyanceAllowanceMonthly}}", "{{TF:PF:ConveyanceAllowanceAnnual}}"),
        ("Self-Education Allowance",     "{{TF:PF:SelfEducationMonthly}}",       "{{TF:PF:SelfEducationAnnual}}"),
    ]

    t5 = doc.add_table(rows=4 + len(fbp_rows), cols=4)
    t5.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_col_widths(t5, W)

    c_t1 = t5.cell(0, 0).merge(t5.cell(0, 3))
    style_cell(c_t1, "Table I", bold=True, size_pt=10, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    c_t1_sub = t5.cell(1, 0).merge(t5.cell(1, 3))
    style_cell(c_t1_sub, "FLEXIBLE BENEFIT PLAN (FBP) STRUCTURE", bold=True, underline=True, size_pt=9.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    style_cell(t5.cell(2, 0), "", bold=True, size_pt=9.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t5.cell(2, 1), "Description", bold=True, size_pt=9.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t5.cell(2, 2), "Monthly Amount", bold=True, size_pt=9.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t5.cell(2, 3), "Annual Amount", bold=True, size_pt=9.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    c_fbp_cat = t5.cell(3, 0).merge(t5.cell(3 + len(fbp_rows) - 1, 0))
    style_cell(c_fbp_cat, "FLEXIBLE BENEFIT\nPLAN (FBP)", bold=True, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=GREY)

    for idx, (label, m_tag, a_tag) in enumerate(fbp_rows, start=3):
        style_cell(t5.cell(idx, 1), label, size_pt=9.5, align=WD_ALIGN_PARAGRAPH.CENTER)
        style_cell(t5.cell(idx, 2), m_tag, size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)
        style_cell(t5.cell(idx, 3), a_tag, size_pt=5.5, align=WD_ALIGN_PARAGRAPH.CENTER)

    tot_idx = 3 + len(fbp_rows)
    c_fbp_tot = t5.cell(tot_idx, 0).merge(t5.cell(tot_idx, 1))
    style_cell(c_fbp_tot, "Total FLEXIBLE BENEFIT PLAN (FBP)", bold=True, size_pt=9.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t5.cell(tot_idx, 2), "{{TF:PF:TotalFBPMonthly}}", bold=True, size_pt=5.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)
    style_cell(t5.cell(tot_idx, 3), "{{TF:PF:TotalFBPAnnual}}", bold=True, size_pt=5.5, color_rgb=WHITE_RGB, align=WD_ALIGN_PARAGRAPH.CENTER, fill_hex=NAVY)

    add_spacer(doc, pt=10)
    add_numbered_note(
        doc, "1.",
        "Indicative take-home pay may vary due to income tax deductions, statutory deductions, employee benefit selections, "
        "attendance adjustments, or changes in applicable laws.",
        space_after=4,
    )

    # ══════════════════════════════════════════════════════════════════════════
    # PAGE 3: FBP Notes 2-6, Separation Policy & Candidate Acknowledgement
    # ══════════════════════════════════════════════════════════════════════════
    doc.add_page_break()

    add_numbered_note(
        doc, "2.",
        "FBP reimbursements, except Conveyance Allowance and Self Education Allowance, may be claimed under the old tax regime "
        "subject to valid supporting documents and applicable tax laws.",
        space_after=6,
    )
    add_numbered_note(
        doc, "3.",
        "Meal coupon benefits shall be governed by applicable tax laws and Company policy and may be availed under both old "
        "and new tax regimes, subject to prevailing regulations.",
        space_after=6,
    )
    add_numbered_note(doc, "4.", "Flexible benefits, reimbursements, and allowances are subject to Company policy and applicable statutory/tax regulations.", space_after=6)
    add_numbered_note(doc, "5.", "Any unclaimed FBP amounts may be treated as taxable income at the end of the financial year, in accordance with applicable tax laws.", space_after=6)
    add_numbered_note(doc, "6.", "The Company does not guarantee tax savings under FBP, and Crafters are encouraged to consult a tax advisor for personalized guidance.", space_after=10)

    add_note_para(
        doc,
        "In the event of separation from the Company, eligibility for FBP reimbursements will be governed by Company policy.",
        space_after=24,
    )

    # Candidate acknowledgement block (required if Zoho Sign template uses action_type="SIGN")
    add_note_para(doc, "Accepted and agreed to by:", space_after=14, bold=True)
    add_note_para(doc, "{{S:R1*}}", space_after=14)
    add_note_para(doc, "Name: {{TF:PF:EmployeeName*}}          Date: {{SD:R1*}}", space_after=4)

    doc.save(OUT_PATH)

    all_text = "\n".join(p.text for p in doc.paragraphs)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                all_text += "\n" + cell.text
    tags = sorted(set(re.findall(r"\{\{[^}]+\}\}", all_text)))
    print(f"Saved {OUT_PATH} with {len(tags)} unique Zoho Sign text tags.")
    for tag in tags:
        print(" ", tag)


if __name__ == "__main__":
    main()
