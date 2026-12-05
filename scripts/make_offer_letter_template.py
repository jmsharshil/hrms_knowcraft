"""
Converts 'Offer Letter.docx' into a clean, 5-page Zoho Sign template-ready document
saved as 'Offer Letter - Zoho Template Ready.docx'.

Preserves ALL embedded letterhead graphics, drawings, and section breaks (<w:sectPr>).
Uses Zoho Sign's official Text Tag syntax:
  - {{TF:PF:FieldName*}}  -> Mandatory Prefill Text Field (Sender / API fills via field_text_data)
  - {{TF:PF:FieldName}}   -> Optional Prefill Text Field
  - {{S:R1*}}             -> Mandatory HR Authorized Signatory Signature (Recipient 1)
  - {{S:R2*}}             -> Mandatory Candidate Signature (Recipient 2)
  - {{SD:R2*}}            -> Mandatory Candidate Sign Date (Recipient 2)

Every FieldName matches build_offer_letter_v2_prefill() in onboarding/utils/zoho_sign.py.
"""

import re
from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

SRC_PATH = "Offer Letter.docx"
OUT_PATH = "Offer Letter - Zoho Template Ready.docx"


def _has_graphic(run_elem):
    return (
        run_elem.find(".//" + qn("w:drawing")) is not None
        or run_elem.find(".//" + qn("w:pict")) is not None
    )


def set_para_text(para, new_text, font_size_pt=None, bold=None, font_name="Arial"):
    """
    Replace paragraph text cleanly while preserving any anchored letterhead images
    (<w:drawing>/<w:pict>) stored inside runs of the same paragraph.
    """
    target_run = None
    for run in para.runs:
        # Remove only text/tab/break children, leaving drawings/picts untouched
        for child in list(run._r):
            if child.tag in (qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")):
                run._r.remove(child)
        if target_run is None and not _has_graphic(run._r):
            target_run = run

    if target_run is None:
        target_run = para.add_run()

    t_el = OxmlElement("w:t")
    if new_text.startswith(" ") or new_text.endswith(" "):
        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t_el.text = new_text
    target_run._r.append(t_el)

    if font_name and "{{" in new_text:
        target_run.font.name = font_name
    if font_size_pt is not None:
        target_run.font.size = Pt(font_size_pt)
    if bold is not None:
        target_run.bold = bold


def shrink_spacer(para, pt=2):
    """Shrink an empty spacer paragraph vertically without deleting XML nodes/anchors."""
    if not para.text.strip() and "sectPr" not in para._p.xml:
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(0)
        para.paragraph_format.line_spacing = Pt(pt)
        for run in para.runs:
            run.font.size = Pt(pt)


def set_cell_text(cell, new_text, font_size_pt=None, bold=None, space_after_pt=None):
    """Replace first paragraph of a cell with new_text and clear extra paragraphs."""
    for i, para in enumerate(cell.paragraphs):
        if i == 0:
            set_para_text(para, new_text, font_size_pt=font_size_pt, bold=bold)
            if space_after_pt is not None:
                para.paragraph_format.space_after = Pt(space_after_pt)
        else:
            set_para_text(para, "")


def insert_para_after(para, text, font_size_pt=9.5, space_before_pt=2, space_after_pt=4, font_name="Arial"):
    """Insert a new paragraph immediately after `para` matching its left indent."""
    new_p = OxmlElement("w:p")
    para._p.addnext(new_p)
    new_para = Paragraph(new_p, para._parent)
    new_para.paragraph_format.left_indent = para.paragraph_format.left_indent
    new_para.paragraph_format.right_indent = Pt(18)
    new_para.paragraph_format.space_before = Pt(space_before_pt)
    new_para.paragraph_format.space_after = Pt(space_after_pt)
    run = new_para.add_run(text)
    run.font.name = font_name
    run.font.size = Pt(font_size_pt)
    return new_para


def main():
    doc = Document(SRC_PATH)

    # Capture original P71 (<w:sectPr> before Table 3) and Table 2 BEFORE inserting new paragraphs
    p71_orig = next(
        (p._p for p in doc.paragraphs[65:] if "sectPr" in p._p.xml),
        None,
    )
    t2_orig = doc.tables[2]._tbl if len(doc.tables) >= 3 else None

    p7_para = None
    name_date_para = None
    report_para = None

    for i, para in enumerate(doc.paragraphs):
        t = para.text

        if i == 0 and t.strip() == "Date:":
            set_para_text(para, "Date: {{TF:PF:OfferDate*}}")

        elif i == 2 and "Mr. /Ms." in t:
            set_para_text(para, "Mr./Ms. {{TF:PF:CandidateName*}}")

        elif i == 3 and t.strip() == "Address:":
            set_para_text(para, "Address: {{TF:PF:CandidateAddress}}")
            para.paragraph_format.right_indent = Pt(18)
            para.paragraph_format.space_after = Pt(12)

        elif i in (4, 5, 6, 9, 11, 13, 15, 17, 19, 20):
            # Tighten Page 1 blank spacers so added Position / BranchAddress / DOJ block fits Page 1 cleanly
            shrink_spacer(para, pt=4 if i in (4, 9, 11, 13, 15, 17) else 2)

        elif "(Designation and Department)" in t:
            set_para_text(
                para,
                "Knowcraft Analytics Private Limited (“Company”) is pleased to offer you full-time "
                "employment with our organization. We believe your skills and experience are an "
                "excellent match for our company and look forward to welcoming you on board. "
                "The detailed specification of your full-time employment is mentioned below and in Annexure A:",
            )
            para.paragraph_format.space_after = Pt(4)
            p7_para = para

        elif i == 8:
            para.paragraph_format.space_before = Pt(6)
            if "probationary period" in t.lower() and "three months" in t.lower():
                set_para_text(para, t.replace("three months", "{{TF:PF:ProbationWords*}}"))

        elif "probationary period" in t.lower() and "three months" in t.lower():
            set_para_text(para, t.replace("three months", "{{TF:PF:ProbationWords*}}"))

        elif "total cost to the company" in t.lower():
            set_para_text(
                para,
                "The details of your compensation breakdown, including benefits, if any, are provided "
                "in the attached Annexure B. Your annual Total Cost to Company (“CTC”) is Rs. {{TF:PF:CTC*}}",
            )

        elif i == 29:
            # Keep any drawing (signature underline/logo) and insert tag cleanly
            set_para_text(para, "{{S:R1*}}")

        elif i == 37:
            set_para_text(para, "{{S:R2*}}")

        elif i in (32, 33, 34, 36, 39):
            shrink_spacer(para, pt=4)

        elif "Name of the Candidate Date:" in t:
            para.paragraph_format.right_indent = Pt(18)
            set_para_text(para, "Name of the Candidate: {{TF:PF:CandidateName*}}")
            para.paragraph_format.space_after = Pt(2)
            name_date_para = para

        elif "report to the office on the first day" in t.lower():
            para.paragraph_format.right_indent = Pt(18)
            set_para_text(
                para,
                "You are requested to report to the office on Date of Joining: {{TF:PF:JoiningDate*}}",
            )
            para.paragraph_format.space_after = Pt(2)
            report_para = para

        elif 50 <= i <= 70:
            # Collapse spacer lines between Page 4 Joining Formalities and Annexure B so T2 moves cleanly onto Page 5
            shrink_spacer(para, pt=1)

    # Insert clean end-of-line detail block immediately after P07
    if p7_para is not None:
        insert_para_after(
            p7_para,
            "Date of Joining: {{TF:PF:JoiningDate*}}",
            font_size_pt=9.5,
            space_before_pt=2,
            space_after_pt=4,
        )
        insert_para_after(
            p7_para,
            "Work / Branch Address: {{TF:PF:BranchAddress*}}",
            font_size_pt=9.5,
            space_before_pt=2,
            space_after_pt=14,
        )
        insert_para_after(
            p7_para,
            "Position & Department: {{TF:PF:DesignationDepartment*}}",
            font_size_pt=9.5,
            space_before_pt=4,
            space_after_pt=2,
        )

    if name_date_para is not None:
        insert_para_after(
            name_date_para,
            "Date: {{SD:R2*}}",
            font_size_pt=9.5,
            space_before_pt=2,
            space_after_pt=2,
        )

    if report_para is not None:
        insert_para_after(
            report_para,
            "Reporting Time: {{TF:PF:ReportingTime*}}",
            font_size_pt=9.5,
            space_before_pt=2,
            space_after_pt=6,
        )

    # Ensure Annexure B (Table 2 + Table 3) starts together at the top of Page 5 (Section 4)
    # Move original P71 (<w:sectPr>) immediately before Table 2 so T2 & T3 stay together on Page 5.
    if p71_orig is not None and t2_orig is not None:
        body_el = doc.element.body
        body_el.remove(p71_orig)
        t2_orig.addprevious(p71_orig)
        if len(doc.sections) >= 5:
            doc.sections[-1].start_type = WD_SECTION.NEW_PAGE

    # ─── 2. Table 0 – Annexure A ─────────────────────────────────────────────
    annex_a_map = {
        "Name:":                              "{{TF:PF:CandidateName*}}",
        "Designation:":                        "{{TF:PF:Designation*}}",
        "Department:":                         "{{TF:PF:Department}}",
        "Date of Joining:":                    "{{TF:PF:JoiningDate*}}",
        "Registered Office Address:":          "{{TF:PF:RegisteredOfficeAddress*}}",
        "Probation Period:":                   "{{TF:PF:ProbationPeriod*}}",
        "Notice Period (On Probation):":       "{{TF:PF:NoticePeriodProbation*}}",
        "Notice Period (After Confirmation):": "{{TF:PF:NoticePeriodConfirmation*}}",
    }
    for row in doc.tables[0].rows:
        label = row.cells[0].text.strip()
        if label in annex_a_map:
            is_addr = label == "Registered Office Address:"
            if is_addr:
                set_cell_text(row.cells[0], "Office / Branch Address:", bold=True)
            set_cell_text(
                row.cells[1],
                annex_a_map[label],
                font_size_pt=8,
                space_after_pt=18 if is_addr else None,
            )

    # ─── 3. Table 2 – Annexure B Header ──────────────────────────────────────
    for row in doc.tables[2].rows:
        for cell in row.cells:
            ct = cell.text.strip()
            if ct == "Name:":
                set_cell_text(cell, "Name: {{TF:PF:CandidateName*}}", font_size_pt=8)
            elif ct == "Designation:":
                set_cell_text(cell, "Designation: {{TF:PF:Designation*}}", font_size_pt=8)

    # ─── 4. Table 3 – Annexure B Salary Table ────────────────────────────────
    salary_map = {
        "Basic +DA":                      ("{{TF:PF:Basic_DA*}}",              "{{TF:PF:Basic_DA_Annual*}}"),
        "BASKET OF ALLOWANCES":           ("{{TF:PF:BasketAllowances}}",       "{{TF:PF:BasketAllowances_Annual}}"),
        "HRA":                            ("{{TF:PF:HRA}}",                    "{{TF:PF:HRA_Annual}}"),
        "Medical Allowance":              ("{{TF:PF:MedicalAllowance}}",       "{{TF:PF:MedicalAllowance_Annual}}"),
        "Leave Travel Allowance":         ("{{TF:PF:LeaveTravelAllowance}}",   "{{TF:PF:LeaveTravelAllowance_Annual}}"),
        "Telephone / Internet Allowance": ("{{TF:PF:TelephoneAllowance}}",     "{{TF:PF:TelephoneAllowance_Annual}}"),
        "Books and Periodicals":          ("{{TF:PF:BooksPeriodicals}}",       "{{TF:PF:BooksPeriodicals_Annual}}"),
        "Uniform Allowance":              ("{{TF:PF:UniformAllowance}}",       "{{TF:PF:UniformAllowance_Annual}}"),
        "Driver's Salary":                ("{{TF:PF:DriverSalary}}",           "{{TF:PF:DriverSalary_Annual}}"),
        "Car Maintenance":                ("{{TF:PF:CarMaintenance}}",         "{{TF:PF:CarMaintenance_Annual}}"),
        "Meals Allowance":                ("{{TF:PF:MealsAllowance}}",         "{{TF:PF:MealsAllowance_Annual}}"),
        "Special Allowance":              ("{{TF:PF:SpecialAllowance}}",       "{{TF:PF:SpecialAllowance_Annual}}"),
        "Children Education Allowance":   ("{{TF:PF:ChildrenEducation}}",      "{{TF:PF:ChildrenEducation_Annual}}"),
        "Conveyance Allowance":           ("{{TF:PF:ConveyanceAllowance}}",    "{{TF:PF:ConveyanceAllowance_Annual}}"),
        "Gross":                          ("{{TF:PF:GrossMonthly*}}",          "{{TF:PF:GrossAnnual*}}"),
        "Insurance":                      ("{{TF:PF:EmployerInsurance}}",      "{{TF:PF:EmployerInsurance_Annual}}"),
        "Variable Component":             ("{{TF:PF:EmployerVariable}}",       "{{TF:PF:EmployerVariable_Annual}}"),
        "Gratuity":                       ("{{TF:PF:EmployerGratuity}}",       "{{TF:PF:EmployerGratuity_Annual}}"),
        "ESIC (Gross*3.25%)":             ("{{TF:PF:EmployerESIC}}",           "{{TF:PF:EmployerESIC_Annual}}"),
        "CTC":                            ("{{TF:PF:CTCMonthly*}}",            "{{TF:PF:CTCAnnual*}}"),
        "PT":                             ("{{TF:PF:EmployeePT}}",             "{{TF:PF:EmployeePT_Annual}}"),
        "ESIC (Gross*0.75%)":             ("{{TF:PF:EmployeeESIC}}",           "{{TF:PF:EmployeeESIC_Annual}}"),
        "Net Salary":                     ("{{TF:PF:NetMonthly*}}",            "{{TF:PF:NetAnnual*}}"),
    }

    pf_seen = 0
    total_seen = 0
    for row in doc.tables[3].rows:
        label_text = row.cells[1].text.strip()
        if label_text == "PF":
            pf_seen += 1
            fields = (
                ("{{TF:PF:EmployerPF}}", "{{TF:PF:EmployerPF_Annual}}")
                if pf_seen == 1
                else ("{{TF:PF:EmployeePF}}", "{{TF:PF:EmployeePF_Annual}}")
            )
        elif label_text == "TOTAL":
            total_seen += 1
            fields = (
                ("{{TF:PF:EmployerTotal}}", "{{TF:PF:EmployerTotal_Annual}}")
                if total_seen == 1
                else ("{{TF:PF:EmployeeTotal}}", "{{TF:PF:EmployeeTotal_Annual}}")
            )
        else:
            fields = salary_map.get(label_text)

        if not fields:
            continue

        set_cell_text(row.cells[2], fields[0], font_size_pt=6)
        set_cell_text(row.cells[3], fields[1], font_size_pt=6)

    doc.save(OUT_PATH)

    all_text = "\n".join(p.text for p in doc.paragraphs)
    for t in doc.tables:
        for r in t.rows:
            for c in r.cells:
                all_text += "\n" + c.text
    tags = sorted(set(re.findall(r"\{\{[^}]+\}\}", all_text)))
    print(f"Saved {OUT_PATH} with {len(tags)} unique Zoho Sign text tags.")


if __name__ == "__main__":
    main()
