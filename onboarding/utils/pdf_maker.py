from django.template.loader import render_to_string
# from weasyprint import HTML
from io import BytesIO
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
# from pypdf import PdfReader, PdfWriter

# def html_to_pdf(template_name, context):
#     html_string = render_to_string(template_name, context)
#     pdf_bytes = HTML(string=html_string).write_pdf()
#     return pdf_bytes

# def html_to_pdf(html_string):
#     pdf_bytes = HTML(string=html_string).write_pdf()
#     return pdf_bytes

from xhtml2pdf import pisa

def html_to_pdf(html_content):
    """
    Convert FULL HTML + CSS to PDF using xhtml2pdf.
    """
    pdf_buffer = BytesIO()
    pisa_status = pisa.CreatePDF(
        html_content,
        dest=pdf_buffer
    )
    
    if pisa_status.err:
        raise Exception("PDF generation error using xhtml2pdf.")

    pdf_buffer.seek(0)
    return pdf_buffer.read()


def html_to_pdf_modern(html_content):
    """
    Render modern HTML + CSS3 (paged media, backgrounds, rotated headers) via WeasyPrint,
    falling back to xhtml2pdf if WeasyPrint system libraries are unavailable.
    """
    try:
        import weasyprint
        return weasyprint.HTML(string=html_content).write_pdf()
    except Exception:
        return html_to_pdf(html_content)


def _get_letterhead_path():
    """Return absolute path to the official Knowcraft letterhead JPEG, or None if missing."""
    import os

    asset_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "assets",
        "knowcraft_letterhead.jpg",
    )
    return asset_path if os.path.exists(asset_path) else None


def _get_letterhead_data_uri():
    """Load the official Knowcraft letterhead JPEG as a base64 data URI for @page backgrounds."""
    import base64

    asset_path = _get_letterhead_path()
    if not asset_path:
        return ""
    with open(asset_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _overlay_letterhead_pdf(content_pdf_bytes, letterhead_path, for_esign=False, pagesize=None):
    """
    Place the Knowcraft letterhead image underneath every page of `content_pdf_bytes`
    using ReportLab + pypdf (used when WeasyPrint is unavailable and xhtml2pdf renders content).
    """
    if not letterhead_path:
        return content_pdf_bytes

    from pypdf import PdfReader, PdfWriter
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm

    target_size = pagesize or A4
    page_w, page_h = target_size
    bg_h = (page_h - 4.5 * mm) if (for_esign and target_size == A4) else page_h

    bg_buffer = BytesIO()
    c = canvas.Canvas(bg_buffer, pagesize=target_size)
    c.drawImage(letterhead_path, 0, 0, width=page_w, height=bg_h)
    c.save()
    bg_bytes = bg_buffer.getvalue()

    content_reader = PdfReader(BytesIO(content_pdf_bytes))
    writer = PdfWriter()
    for content_page in content_reader.pages:
        bg_page = PdfReader(BytesIO(bg_bytes)).pages[0]
        bg_page.merge_page(content_page)
        writer.add_page(bg_page)

    out_buffer = BytesIO()
    writer.write(out_buffer)
    return out_buffer.getvalue()

# def fill_pdf_overlay(template_path, data):
#     # Create overlay in memory
#     overlay_buffer = BytesIO()
#     c = canvas.Canvas(overlay_buffer, pagesize=letter)

#     # Draw dynamic values (set coordinates as needed)
#     c.drawString(100, 700, data["employee_name"])
#     c.drawString(100, 680, data["position"])
#     c.drawString(100, 660, data["salary"])
#     c.drawString(100, 640, data["joining_date"])
#     c.save()

#     overlay_buffer.seek(0)

#     # Read PDFs
#     template_pdf = PdfReader(template_path)
#     overlay_pdf = PdfReader(overlay_buffer)

#     writer = PdfWriter()

#     # Merge the overlay onto the first page
#     base_page = template_pdf.pages[0]
#     base_page.merge_page(overlay_pdf.pages[0])
#     writer.add_page(base_page)

#     # Output final PDF as bytes
#     output_buffer = BytesIO()
#     writer.write(output_buffer)
#     output_buffer.seek(0)

#     return output_buffer.read()


def generate_offer_letter(candidate):
    """
    Generate a simple PDF for testing purposes.
    Returns a tuple: (filename, bytes_content, mimetype)
    """
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=letter)

    c.drawString(100, 750, f"Offer Letter for {candidate.candidate_name}")
    c.drawString(100, 730, f"Email: {candidate.candidate_email}")
    c.save()

    buffer.seek(0)
    pdf_bytes = buffer.read()

    filename = f"offer_letter_{candidate.id}.pdf"
    return (filename, pdf_bytes, "application/pdf")

def generate_survey_pdf(survey_response, structure):
    """
    Generate a professional PDF from a SurveyResponse with Knowcraft branding.
    Returns a tuple: (filename, bytes_content, mimetype)
    """
    import base64, requests as req_lib

    # ── Fetch & embed logo as base64 (xhtml2pdf cannot load external URLs) ───
    logo_b64 = ""
    logo_mime = "image/png"
    try:
        logo_resp = req_lib.get(
            "https://hireprostorage.blob.core.windows.net/media/knowcraft_logo.png",
            timeout=8
        )
        if logo_resp.status_code == 200:
            logo_b64 = base64.b64encode(logo_resp.content).decode("utf-8")
    except Exception:
        pass  # logo is optional — PDF still renders without it

    logo_tag = (
        f'<img src="data:{logo_mime};base64,{logo_b64}" '
        f'alt="Knowcraft Analytics" style="height:50px; display:block; margin:0 auto;">'
        if logo_b64 else
        '<span style="font-size:22px; font-weight:700; color:#1e3a5f; letter-spacing:1px;">Knowcraft Analytics</span>'
    )

    # ── Meta ─────────────────────────────────────────────────────────────────
    candidate   = survey_response.job_application
    survey_title = structure.get('title', 'Survey Report')
    submitted   = survey_response.submitted_at
    submitted_str = submitted.strftime('%d %B %Y, %I:%M %p') if submitted else 'N/A'

    # Role & department
    role = dept = ""
    try:
        role = candidate.job.mrf.designation.name if candidate.job and candidate.job.mrf else ""
        dept = candidate.job.mrf.department.name  if candidate.job and candidate.job.mrf else ""
    except Exception:
        pass

    # ── Answer badge helper ───────────────────────────────────────────────────
    SCALE_COLORS = {
        "strongly_agree":    ("#d1fae5", "#065f46"),   # green
        "agree":             ("#dbeafe", "#1e40af"),   # blue
        "neutral":           ("#fef9c3", "#713f12"),   # yellow
        "disagree":          ("#ffedd5", "#9a3412"),   # orange
        "strongly_disagree": ("#fee2e2", "#991b1b"),   # red
    }

    def answer_badge(raw):
        """Return a styled span for a scale answer, or plain text for free text."""
        if not raw:
            return '<span style="color:#94a3b8; font-style:italic;">No response</span>'
        key = raw.lower().replace(" ", "_") if isinstance(raw, str) else ""
        if key in SCALE_COLORS:
            bg, fg = SCALE_COLORS[key]
            label = raw.replace("_", " ").title()
            return (
                f'<span style="display:inline-block; padding:3px 12px; border-radius:20px; '
                f'background:{bg}; color:{fg}; font-weight:600; font-size:11px;">{label}</span>'
            )
        # Long free-text answer
        return f'<span style="color:#1e293b;">{raw}</span>'

    # ── Build responses map ───────────────────────────────────────────────────
    responses = survey_response.responses or {}
    sections  = structure.get('sections', [])

    # ── Sections HTML ─────────────────────────────────────────────────────────
    sections_html = ""
    processed_qids = set()
    for s_idx, section in enumerate(sections):
        sections_html += f"""
        <div style="margin-top:22px; page-break-inside:avoid;">
            <div style="background:#1e3a5f; color:#ffffff; padding:9px 16px;
                        font-size:12px; font-weight:700; letter-spacing:0.4px;
                        margin-bottom:8px;">
                {section.get('title', 'Section')}
            </div>
        """
        for q_idx, q in enumerate(section.get('questions', [])):
            qid     = str(q.get('id'))
            processed_qids.add(qid)
            qtext   = q.get('text', '')
            raw_ans = responses.get(qid)
            badge   = answer_badge(raw_ans)
            row_bg  = "#f8fafc" if q_idx % 2 == 0 else "#ffffff"

            sections_html += f"""
            <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:8px; background:{row_bg}; border:1px solid #e2e8f0;">
                <tr>
                    <td style="width:6%; padding:12px 2px 12px 10px; color:#64748b; font-size:11px; font-weight:700; vertical-align:top; text-align:right;">
                        {qid}.
                    </td>
                    <td style="width:64%; padding:12px 10px 12px 10px; font-size:12px; color:#334155; vertical-align:top; line-height:16px;">
                        {qtext}
                    </td>
                    <td style="width:30%; padding:12px 12px 12px 0; text-align:right; vertical-align:top;">
                        {badge}
                    </td>
                </tr>
            </table>
            """
        sections_html += "</div>"

    unprocessed_qids = set(responses.keys()) - processed_qids
    if unprocessed_qids:
        def sort_key(k):
            try:
                return (0, int(k))
            except ValueError:
                return (1, str(k))
        
        sorted_unprocessed = sorted(list(unprocessed_qids), key=sort_key)
        
        sections_html += f"""
        <div style="margin-top:22px; page-break-inside:avoid;">
            <div style="background:#1e3a5f; color:#ffffff; padding:9px 16px;
                        font-size:12px; font-weight:700; letter-spacing:0.4px;
                        margin-bottom:8px;">
                Additional Responses
            </div>
        """
        for q_idx, qid in enumerate(sorted_unprocessed):
            qtext   = f"Question ID: {qid}"
            raw_ans = responses.get(qid)
            badge   = answer_badge(raw_ans)
            row_bg  = "#f8fafc" if q_idx % 2 == 0 else "#ffffff"

            sections_html += f"""
            <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:8px; background:{row_bg}; border:1px solid #e2e8f0;">
                <tr>
                    <td style="width:6%; padding:12px 2px 12px 10px; color:#64748b; font-size:11px; font-weight:700; vertical-align:top; text-align:right;">
                        {qid}.
                    </td>
                    <td style="width:64%; padding:12px 10px 12px 10px; font-size:12px; color:#334155; vertical-align:top; line-height:16px;">
                        {qtext}
                    </td>
                    <td style="width:30%; padding:12px 12px 12px 0; text-align:right; vertical-align:top;">
                        {badge}
                    </td>
                </tr>
            </table>
            """
        sections_html += "</div>"

    # ── Summary rows (single-column label/value pairs, no overflow) ──────────
    joining_str = candidate.joining_date.strftime('%d %B %Y') if candidate.joining_date else '—'

    def info_row(label, value):
        return f"""
        <tr>
            <td style="padding:10px 10px 10px 15px; width:30%; color:#475569;
                       font-weight:600; font-size:11px; vertical-align:top;
                       border-bottom:0.5px solid #cbd5e1;">{label}</td>
            <td style="padding:10px 15px 10px 10px; color:#0f172a; font-size:12px;
                       vertical-align:top; border-bottom:0.5px solid #cbd5e1;">{value}</td>
        </tr>"""

    summary_rows = (
        info_row("Candidate Name", f"<strong>{candidate.candidate_name}</strong>") +
        info_row("Survey Type", survey_response.get_survey_type_display()) +
        info_row("Role", role or "—") +
        info_row("Department", dept or "—") +
        info_row("Date of Joining", joining_str) +
        info_row("Submitted On", submitted_str) +
        info_row("Respondent", survey_response.respondent_name or "—") +
        info_row("Respondent Email", survey_response.respondent_email or "—")
    )

    # ── Full HTML document ────────────────────────────────────────────────────
    html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
    @page {{
        size: A4;
        margin: 12mm 15mm 20mm 15mm;
        @frame footer_frame {{
            -pdf-frame-content: footer_content;
            left: 15mm; right: 15mm; bottom: 5mm; height: 10mm;
        }}
    }}
    body {{
        font-family: Helvetica, Arial, sans-serif;
        font-size: 12px;
        color: #1e293b;
        background: #ffffff;
        margin: 0;
    }}
</style>
</head>
<body>

<!-- ── Fixed Footer ── -->
<div id="footer_content" style="text-align: center; font-size: 9px; color: #94a3b8; border-top: 1px solid #e2e8f0; padding-top: 6px;">
    Knowcraft Analytics Private Limited  &nbsp;|&nbsp;  Confidential – HR Use Only  &nbsp;|&nbsp;  Generated on {submitted_str}
</div>

<!-- ── Header ── -->
<div style="text-align: center; margin-bottom: 18px;">
    <div style="margin-bottom: 8px;">
        {logo_tag}
    </div>
    <div style="font-size:17px; font-weight:700; color:#1e3a5f; margin-bottom: 8px; letter-spacing:0.3px;">
        {survey_title}
    </div>
    <div style="font-size:11px; color:#64748b; margin-bottom: 12px;">
        Human Resources &nbsp;&bull;&nbsp; Onboarding Feedback Report
        &nbsp;&nbsp;
        <span style="background:#fef2f2; color:#991b1b; font-size:10px;
                     font-weight:700; padding:2px 8px; border:1px solid #fecaca;">
            CONFIDENTIAL
        </span>
    </div>
    <div style="border-bottom: 3px solid #1e3a5f; width: 100%;"></div>
</div>

<!-- ── Summary Card ── -->
<table width="100%" cellpadding="0" cellspacing="0"
       style="background:#f0f7ff; border-left:1px solid #bfdbfe; border-right:1px solid #bfdbfe; border-top:4px solid #1e3a5f; margin-bottom:22px;">
    {summary_rows}
</table>

<!-- ── Survey Sections ── -->
{sections_html}

</body>
</html>"""

    pdf_bytes = html_to_pdf(html)
    safe_name = candidate.candidate_name.replace(' ', '_').replace('/', '_')
    filename  = f"{survey_response.survey_type}_{safe_name}.pdf"
    return (filename, pdf_bytes, "application/pdf")


# ─────────────────────────────────────────────────────────────────────────────
# Approval Note PDF
# ─────────────────────────────────────────────────────────────────────────────

def generate_approval_note_pdf(note):
    """
    Generate a full branded Approval Note PDF from an ApprovalNote instance.
    The PDF mirrors the email sent to the hiring manager – with Candidate
    Details, Interview Rounds (interviewers + scores) and Offer & Other
    Details tables, plus approval status and metadata.

    Returns: (filename, bytes, mimetype)
    """
    import base64, html as html_lib, requests as req_lib

    # ── Logo ─────────────────────────────────────────────────────────────────
    logo_b64 = ""
    try:
        r = req_lib.get(
            "https://hireprostorage.blob.core.windows.net/media/knowcraft_logo.png",
            timeout=3
        )
        if r.status_code == 200:
            logo_b64 = base64.b64encode(r.content).decode("utf-8")
    except Exception:
        pass

    logo_tag = (
        f'<img src="data:image/png;base64,{logo_b64}" '
        f'alt="Knowcraft Analytics" style="height:48px; display:block; margin:0 auto;">'
        if logo_b64 else
        '<span style="font-size:22px; font-weight:700; color:#1e3a5f;">Knowcraft Analytics</span>'
    )

    def clean_val(v, default="—", escape=True):
        if v is None:
            return default
        s = str(v).strip()
        if not s or s.lower() in {"none", "null", "undefined", "-", "—"}:
            return default
        return html_lib.escape(s) if escape else s

    # ── Data ─────────────────────────────────────────────────────────────────
    p = note.payload or {}
    cand = note.candidate

    candidate_name_raw = clean_val(p.get("candidate_name") or (cand.candidate_name if cand else None), default="N/A", escape=False)
    candidate_name = html_lib.escape(candidate_name_raw)
    designation = clean_val(p.get("designation") or (cand.job.mrf.designation.name if cand and cand.job and cand.job.mrf and cand.job.mrf.designation else None))
    department = clean_val(p.get("department") or (cand.job.mrf.department.name if cand and cand.job and cand.job.mrf and cand.job.mrf.department else None))
    experience = clean_val(p.get("experience") or (cand.experience_years if cand else None))
    qualification = clean_val(p.get("qualification"))
    last_org = clean_val(p.get("last_organization"))

    hr_interviewer    = clean_val(p.get("hr_round_interviewer"))
    tech_interviewer  = clean_val(p.get("tech_round_interviewer"))
    case_interviewer  = clean_val(p.get("case_study_round_interviewer"))
    final_interviewer = clean_val(p.get("final_round_interviewer"))
    mgmt_interviewer  = clean_val(p.get("management_client_round_interviewer"))

    hr_score    = clean_val(p.get("hr_round_score"))
    tech_score  = clean_val(p.get("tech_round_score"))
    case_score  = clean_val(p.get("case_study_round_score"))
    final_score = clean_val(p.get("final_round_score"))
    mgmt_score  = clean_val(p.get("management_client_round_score"))

    # If payload didn't contain interviewer or score, fallback to candidate's feedbacks in DB
    if cand:
        for fb in cand.interview_feedbacks.all():
            r = fb.interview_round
            avg_score = fb.get_round_avg()
            score_str = f"{avg_score:.1f}/5" if (avg_score and avg_score > 0) else None
            if r == "hr_round":
                if hr_interviewer == "—": hr_interviewer = clean_val(fb.interviewer_name)
                if hr_score == "—" and score_str: hr_score = score_str
            elif r == "technical_round":
                if tech_interviewer == "—": tech_interviewer = clean_val(fb.interviewer_name)
                if tech_score == "—" and score_str: tech_score = score_str
            elif r == "case_study_round":
                if case_interviewer == "—": case_interviewer = clean_val(fb.interviewer_name)
                if case_score == "—" and score_str: case_score = score_str
            elif r == "final_round":
                if final_interviewer == "—": final_interviewer = clean_val(fb.interviewer_name)
                if final_score == "—" and score_str: final_score = score_str
            elif r == "management_client_round":
                if mgmt_interviewer == "—": mgmt_interviewer = clean_val(fb.interviewer_name)
                if mgmt_score == "—" and score_str: mgmt_score = score_str

    current_ctc  = clean_val(p.get("current_ctc"))
    expected_ctc = clean_val(p.get("expected_ctc"))
    offered_ctc  = clean_val(p.get("offered_ctc"))
    notice       = clean_val(p.get("notice_period"))
    location     = clean_val(p.get("office_location"))
    source       = clean_val(p.get("source"))
    mrf          = clean_val(p.get("mrf"))
    hiring_type  = clean_val(p.get("hiring_type"))
    remarks      = clean_val(p.get("remarks"), default="")

    approver_name  = html_lib.escape(note.manager.name) if note.manager and note.manager.name else "N/A"
    created_by     = html_lib.escape(note.created_by.name) if note.created_by and note.created_by.name else "N/A"
    created_at_str = note.created_at.strftime("%d %B %Y, %I:%M %p") if note.created_at else "N/A"
    status_display = html_lib.escape(note.get_status_display() if note.status else (note.status or "N/A"))

    STATUS_BADGE = {
        "approved":          ("#d1fae5", "#065f46"),
        "approval_pending":  ("#fef9c3", "#713f12"),
        "approval_rejected": ("#fee2e2", "#991b1b"),
        "joined":            ("#dbeafe", "#1e40af"),
    }
    badge_bg, badge_fg = STATUS_BADGE.get(note.status, ("#e0e7ff", "#3730a3"))

    def info_row(label, value, alt=False):
        bg = "#f8fafc" if alt else "#ffffff"
        return f"""
        <tr style="background:{bg};">
            <td style="padding:8px 12px; width:36%; font-weight:600; color:#374151;
                       font-size:11px; border:1px solid #e2e8f0;">{label}</td>
            <td style="padding:8px 12px; width:64%; font-size:11px; color:#111827;
                       border:1px solid #e2e8f0;">{value}</td>
        </tr>"""

    def section_header_div(title):
        return f"""
        <div style="background:#1e3a5f; color:#ffffff; padding:7px 12px;
                    font-size:12px; font-weight:700; letter-spacing:0.3px;
                    border:1px solid #1e3a5f; margin-top:14px;">
            {title}
        </div>"""

    remarks_row = (
        info_row("Remarks", remarks, alt=True) if remarks else ""
    )

    html = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8">
<style>
    @page {{
        size: A4;
        margin: 12mm 15mm 20mm 15mm;
        @frame footer_frame {{
            -pdf-frame-content: footer_content;
            left: 15mm; right: 15mm; bottom: 5mm; height: 10mm;
        }}
    }}
    body {{
        font-family: Helvetica, Arial, sans-serif;
        font-size: 11px;
        color: #1e293b;
        background: #ffffff;
        margin: 0;
    }}
    table {{ border-collapse: collapse; width: 100%; }}
</style>
</head>
<body>

<!-- Footer -->
<div id="footer_content" style="text-align:center; font-size:9px; color:#94a3b8;
     border-top:1px solid #e2e8f0; padding-top:6px;">
    Knowcraft Analytics Private Limited &nbsp;|&nbsp; Confidential – HR Use Only
    &nbsp;|&nbsp; Generated on {created_at_str}
</div>

<!-- Header -->
<div style="text-align:center; margin-bottom:16px;">
    <div style="margin-bottom:8px;">{logo_tag}</div>
    <div style="font-size:18px; font-weight:700; color:#1e3a5f; margin-bottom:4px;">
        Approval Note – Candidate Hiring
    </div>
    <div style="font-size:11px; color:#64748b; margin-bottom:10px;">
        Human Resources &nbsp;•&nbsp; Talent Acquisition
        &nbsp;&nbsp;
        <span style="background:#fef2f2; color:#991b1b; font-size:10px;
                     font-weight:700; padding:2px 8px; border:1px solid #fecaca;">
            CONFIDENTIAL
        </span>
    </div>
    <div style="border-bottom:2px solid #1e3a5f; width:100%;"></div>
</div>

<!-- Approval Status Banner -->
<div style="background:{badge_bg}; color:{badge_fg}; border:1px solid {badge_fg};
            border-radius:4px; padding:9px 14px; margin-bottom:16px;
            font-size:12px; font-weight:700; text-align:center;">
    Status: {status_display}
    &nbsp;&nbsp;|&nbsp;&nbsp;
    Approver: {approver_name}
    &nbsp;&nbsp;|&nbsp;&nbsp;
    Requested By: {created_by}
    &nbsp;&nbsp;|&nbsp;&nbsp;
    Date: {created_at_str}
</div>

<!-- Candidate Details -->
<div style="page-break-inside:avoid;">
{section_header_div("Candidate Details")}
<table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px; border-collapse:collapse;">
    {info_row("Name of Candidate", f"<strong>{candidate_name}</strong>", alt=True)}
    {info_row("Designation", designation)}
    {info_row("Department", department, alt=True)}
    {info_row("Experience", experience)}
    {info_row("Qualification", qualification, alt=True)}
    {info_row("Last Organization", last_org)}
</table>
</div>

<!-- Interview Rounds -->
<div style="page-break-inside:avoid;">
{section_header_div("Interview Rounds – Interviewers")}
<table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px; border-collapse:collapse;">
    {info_row("HR Round", hr_interviewer, alt=True)}
    {info_row("Technical Round", tech_interviewer)}
    {info_row("Case Study Round", case_interviewer, alt=True)}
    {info_row("Final Round", final_interviewer)}
    {info_row("Management / Client Round", mgmt_interviewer, alt=True)}
</table>
</div>

<div style="page-break-inside:avoid;">
{section_header_div("Interview Scores")}
<table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px; border-collapse:collapse;">
    {info_row("HR Round Score", hr_score, alt=True)}
    {info_row("Technical Round Score", tech_score)}
    {info_row("Case Study Round Score", case_score, alt=True)}
    {info_row("Final Round Score", final_score)}
    {info_row("Management / Client Round Score", mgmt_score, alt=True)}
</table>
</div>

<!-- Offer & Other Details -->
<div style="page-break-inside:avoid;">
{section_header_div("Offer &amp; Other Details")}
<table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px; border-collapse:collapse;">
    {info_row("Current / Last Drawn CTC", current_ctc, alt=True)}
    {info_row("Expected CTC", expected_ctc)}
    {info_row("CTC to be Offered", f"<strong>{offered_ctc}</strong>", alt=True)}
    {info_row("Notice Period", notice)}
    {info_row("Office Location", location, alt=True)}
    {info_row("Source", source)}
    {info_row("MRF", mrf, alt=True)}
    {info_row("New / Replacement", hiring_type)}
    {remarks_row}
</table>
</div>

<p style="font-size:10px; color:#64748b; margin-top:20px; text-align:center;">
    This document is auto-generated by the Knowcraft HRMS. For queries, contact HR.
</p>

</body>
</html>"""

    pdf_bytes = html_to_pdf(html)
    safe = candidate_name_raw.replace(" ", "_").replace("/", "_")
    filename = f"Approval_Note_{safe}.pdf"
    return (filename, pdf_bytes, "application/pdf")


# ─────────────────────────────────────────────────────────────────────────────
# Interview Feedback PDF
# ─────────────────────────────────────────────────────────────────────────────

def generate_interview_feedback_pdf(fb):
    """
    Generate a detailed Interview Feedback PDF from an InterviewFeedback instance.
    Includes: candidate/round metadata, dynamically included ratings with colour-coded
    scores and remarks (omitting blank/unrated dimensions), candidate profile fields
    (only non-blank fields), behavioural/cultural notes, and the final hiring recommendation.

    Returns: (filename, bytes, mimetype)
    """
    import base64, requests as req_lib

    # ── Logo ─────────────────────────────────────────────────────────────────
    logo_b64 = ""
    try:
        r = req_lib.get(
            "https://hireprostorage.blob.core.windows.net/media/knowcraft_logo.png",
            timeout=8
        )
        if r.status_code == 200:
            logo_b64 = base64.b64encode(r.content).decode("utf-8")
    except Exception:
        pass

    logo_tag = (
        f'<img src="data:image/png;base64,{logo_b64}" '
        f'alt="Knowcraft Analytics" style="height:48px; display:block; margin:0 auto;">'
        if logo_b64 else
        '<span style="font-size:22px; font-weight:700; color:#1e3a5f;">Knowcraft Analytics</span>'
    )

    # ── Meta ─────────────────────────────────────────────────────────────────
    candidate       = fb.job_application
    candidate_name  = candidate.candidate_name if candidate else "N/A"
    round_display   = fb.get_interview_round_display() if hasattr(fb, "get_interview_round_display") else (fb.interview_round or "Interview")
    interviewer     = fb.interviewer_name or "N/A"
    interview_date  = fb.interview_date.strftime("%d %B %Y") if fb.interview_date else "N/A"
    created_str     = fb.created_at.strftime("%d %B %Y, %I:%M %p") if fb.created_at else "N/A"

    # Hiring recommendation badge
    HIRE_BADGE = {
        "hire":        ("#d1fae5", "#065f46", "✓ Hire"),
        "strong_hire": ("#bbf7d0", "#14532d", "✓✓ Strong Hire"),
        "reject":      ("#fee2e2", "#991b1b", "✗ Reject"),
    }
    badge_bg, badge_fg, badge_label = HIRE_BADGE.get(
        fb.is_selected, ("#e0e7ff", "#3730a3", fb.is_selected or "Pending")
    )

    def is_valid_str(val):
        if val is None:
            return False
        s = str(val).strip()
        return bool(s and s.lower() not in {"-", "—", "none", "null", "undefined"})

    def is_valid_score(val):
        if val is None:
            return False
        try:
            return float(val) > 0
        except (ValueError, TypeError):
            return False

    def score_bar(score):
        """Return an inline coloured score indicator (0 to 5 scale)."""
        try:
            val = float(score)
        except (TypeError, ValueError):
            val = 0
        if val <= 0:
            return '<span style="color:#94a3b8; font-size:11px;">—</span>'
        pct = min(int(val / 5 * 100), 100)
        colour = "#16a34a" if val >= 4 else ("#ca8a04" if val >= 2.5 else "#dc2626")
        return (
            f'<span style="font-weight:700; color:{colour};">{val:.1f}/5</span>'
            f'&nbsp;<span style="display:inline-block; width:80px; height:8px; '
            f'background:#e2e8f0; border-radius:4px; vertical-align:middle;">'
            f'<span style="display:inline-block; width:{pct}%; height:8px; '
            f'background:{colour}; border-radius:4px;"></span></span>'
        )

    def rating_row(label, score, remark=None, alt=False):
        bg = "#f8fafc" if alt else "#ffffff"
        remark_str = str(remark).strip() if is_valid_str(remark) else ""
        remark_cell = (
            f'<td style="padding:8px 12px; font-size:11px; color:#475569; '
            f'border:1px solid #e2e8f0; font-style:italic; width:44%;">{remark_str}</td>'
            if remark_str else
            f'<td style="padding:8px 12px; border:1px solid #e2e8f0; '
            f'color:#cbd5e1; font-size:11px; width:44%;">—</td>'
        )
        return f"""
        <tr style="background:{bg};">
            <td style="padding:8px 12px; width:34%; font-size:11px;
                       font-weight:600; color:#374151; border:1px solid #e2e8f0;">{label}</td>
            <td style="padding:8px 12px; width:22%; border:1px solid #e2e8f0;">{score_bar(score)}</td>
            {remark_cell}
        </tr>"""

    def info_row(label, value, alt=False):
        bg = "#f8fafc" if alt else "#ffffff"
        return f"""
        <tr style="background:{bg};">
            <td style="padding:8px 12px; width:36%; font-weight:600; color:#374151;
                       font-size:11px; border:1px solid #e2e8f0;">{label}</td>
            <td style="padding:8px 12px; width:64%; font-size:11px; color:#111827;
                       border:1px solid #e2e8f0;">{value}</td>
        </tr>"""

    # ── Ratings: Check all dimensions and filter out unrated/blank ────────────
    CORE_DIMENSIONS = [
        ("Communication",        fb.communication_rating,        fb.communication_rating_remark),
        ("Technical Skill",      fb.technical_skill_rating,      fb.technical_skill_rating_remark),
        ("Attitude & Intent",    fb.attitude_intent_rating,      fb.attitude_intent_rating_remark),
        ("Team Handling",        fb.team_handling_rating,        fb.team_handling_rating_remark),
        ("Stability",            fb.stability_rating,            fb.stability_rating_remark),
        ("Problem Solving",      fb.problem_solving_rating,      fb.problem_solving_rating_remark),
        ("Analytical Thinking",  fb.analytical_thinking_rating,  fb.analytical_thinking_rating_remark),
        ("Cultural Fit",         fb.cultural_fit_rating,         fb.cultural_fit_rating_remark),
        ("Competency",           fb.competency_rating,           fb.competency_rating_remark),
        ("Interpersonal Skills", fb.interpersonal_skills_rating, fb.interpersonal_skills_rating_remark),
    ]

    LEADERSHIP_DIMENSIONS = [
        ("Leadership Skills", fb.leadership_skills_rating, fb.leadership_skills_rating_remark),
        ("Learning Agility",  fb.learning_agility_rating,  fb.learning_agility_rating_remark),
        ("Problem Solving / Critical Thinking / Decision Making",
         fb.problem_solving_critical_thinking_decision_making_rating,
         fb.problem_solving_critical_thinking_decision_making_rating_remark),
        ("Business Acumen / Industry Understanding",
         fb.business_acumen_industry_understanding_rating,
         fb.business_acumen_industry_understanding_rating_remark),
        ("Ownership & Accountability",
         fb.ownership_accountibility_rating,
         fb.ownership_accountibility_rating_remark),
    ]

    valid_core = [
        (label, score, remark) for label, score, remark in CORE_DIMENSIONS
        if is_valid_score(score) or is_valid_str(remark)
    ]
    valid_leadership = [
        (label, score, remark) for label, score, remark in LEADERSHIP_DIMENSIONS
        if is_valid_score(score) or is_valid_str(remark)
    ]

    core_ratings_table = ""
    if valid_core:
        rows = "".join(
            rating_row(label, score, remark, alt=(i % 2 == 1))
            for i, (label, score, remark) in enumerate(valid_core)
        )
        core_ratings_table = f"""
        <div style="background:#1e3a5f; color:#ffffff; padding:7px 12px;
                    font-size:12px; font-weight:700; border:1px solid #1e3a5f; margin-top:14px;">
            Core Ratings &amp; Remarks
        </div>
        <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px; border-collapse:collapse;">
            <tr style="background:#e0e7ff;">
                <td style="padding:8px 12px; font-size:11px; font-weight:700; color:#374151;
                           border:1px solid #e2e8f0; width:34%;">Dimension</td>
                <td style="padding:8px 12px; font-size:11px; font-weight:700; color:#374151;
                           border:1px solid #e2e8f0; width:22%;">Score</td>
                <td style="padding:8px 12px; font-size:11px; font-weight:700; color:#374151;
                           border:1px solid #e2e8f0; width:44%;">Remarks</td>
            </tr>
            {rows}
        </table>"""

    leadership_ratings_table = ""
    if valid_leadership:
        rows = "".join(
            rating_row(label, score, remark, alt=(i % 2 == 1))
            for i, (label, score, remark) in enumerate(valid_leadership)
        )
        leadership_ratings_table = f"""
        <div style="background:#1e3a5f; color:#ffffff; padding:7px 12px;
                    font-size:12px; font-weight:700; border:1px solid #1e3a5f; margin-top:14px;">
            Leadership &amp; Strategic Ratings
        </div>
        <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px; border-collapse:collapse;">
            <tr style="background:#e0e7ff;">
                <td style="padding:8px 12px; font-size:11px; font-weight:700; color:#374151;
                           border:1px solid #e2e8f0; width:34%;">Dimension</td>
                <td style="padding:8px 12px; font-size:11px; font-weight:700; color:#374151;
                           border:1px solid #e2e8f0; width:22%;">Score</td>
                <td style="padding:8px 12px; font-size:11px; font-weight:700; color:#374151;
                           border:1px solid #e2e8f0; width:44%;">Remarks</td>
            </tr>
            {rows}
        </table>"""

    # Round average score
    avg = fb.get_round_avg()
    if not avg or float(avg) == 0:
        all_eval_scores = [
            float(s) for _, s, _ in (valid_core + valid_leadership)
            if is_valid_score(s)
        ]
        if all_eval_scores:
            avg = round(sum(all_eval_scores) / len(all_eval_scores), 1)

    # ── Summary Card Rows (Dynamic) ───────────────────────────────────────────
    summary_card_rows = [
        f"""<tr>
            <td style="padding:8px 12px; width:30%; color:#475569; font-weight:600;
                       font-size:11px; vertical-align:top; border-bottom:0.5px solid #cbd5e1;">
                Candidate Name</td>
            <td style="padding:8px 12px; color:#0f172a; font-size:12px; font-weight:700;
                       border-bottom:0.5px solid #cbd5e1;">{candidate_name}</td>
        </tr>""",
        f"""<tr>
            <td style="padding:8px 12px; color:#475569; font-weight:600; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">Interview Round</td>
            <td style="padding:8px 12px; color:#0f172a; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">{round_display}</td>
        </tr>""",
        f"""<tr>
            <td style="padding:8px 12px; color:#475569; font-weight:600; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">Interviewer</td>
            <td style="padding:8px 12px; color:#0f172a; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">{interviewer}</td>
        </tr>""",
        f"""<tr>
            <td style="padding:8px 12px; color:#475569; font-weight:600; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">Interview Date</td>
            <td style="padding:8px 12px; color:#0f172a; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">{interview_date}</td>
        </tr>"""
    ]

    if is_valid_str(fb.department):
        summary_card_rows.append(f"""<tr>
            <td style="padding:8px 12px; color:#475569; font-weight:600; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">Department</td>
            <td style="padding:8px 12px; color:#0f172a; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">{str(fb.department).strip()}</td>
        </tr>""")

    if is_valid_str(fb.designation):
        summary_card_rows.append(f"""<tr>
            <td style="padding:8px 12px; color:#475569; font-weight:600; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">Designation</td>
            <td style="padding:8px 12px; color:#0f172a; font-size:11px;
                       border-bottom:0.5px solid #cbd5e1;">{str(fb.designation).strip()}</td>
        </tr>""")

    if avg and float(avg) > 0:
        summary_card_rows.append(f"""<tr>
            <td style="padding:8px 12px; color:#475569; font-weight:600; font-size:11px;">
                Round Average Score</td>
            <td style="padding:8px 12px; font-size:11px;">{score_bar(avg)}</td>
        </tr>""")

    summary_card_html = "".join(summary_card_rows)

    # ── Candidate Profile: Only include non-blank / non-null fields ───────────
    PROFILE_FIELDS = [
        ("Qualification",              fb.qualification),
        ("Current Organisation",       fb.current_organization),
        ("Organisation Location",      fb.current_organization_location),
        ("Current Designation",        fb.current_designation),
        ("Current Location",           fb.current_location),
        ("Hometown",                   fb.hometown),
        ("Preferred Location",         fb.preferred_location),
        ("Work Mode",                  fb.work_mode),
        ("Current CTC",                fb.current_ctc),
        ("Expected CTC",               fb.expected_ctc),
        ("Notice Period",              fb.notice_period),
        ("Bond",                       fb.bond),
        ("Reason for Job Change",      fb.job_change_reason),
        ("Role & Responsibility",      fb.role_responsibility),
    ]

    valid_profile = [
        (label, str(val).strip()) for label, val in PROFILE_FIELDS
        if is_valid_str(val)
    ]

    profile_table = ""
    if valid_profile:
        rows = "".join(
            info_row(label, val, alt=(i % 2 == 1))
            for i, (label, val) in enumerate(valid_profile)
        )
        profile_table = f"""
        <div style="background:#1e3a5f; color:#ffffff; padding:7px 12px;
                    font-size:12px; font-weight:700; border:1px solid #1e3a5f; margin-top:14px;">
            Candidate Profile &amp; Interview Details
        </div>
        <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:14px; border-collapse:collapse;">
            {rows}
        </table>"""

    # ── Notes & Observations: Only include non-blank / non-null fields ────────
    def notes_block(label, value):
        if not is_valid_str(value):
            return ""
        return f"""
        <div style="margin-bottom:12px; page-break-inside:avoid;">
            <div style="background:#1e3a5f; color:#fff; padding:7px 12px;
                        font-size:11px; font-weight:700; margin-bottom:0;">{label}</div>
            <div style="background:#f8fafc; border:1px solid #e2e8f0;
                        padding:10px 12px; font-size:11px; color:#1e293b;
                        line-height:1.5;">{value}</div>
        </div>"""

    NOTES_FIELDS = [
        ("Strengths",                                    fb.strengths),
        ("Areas of Improvement",                         fb.areas_of_improvement),
        ("Strength & Areas of Improvement",              fb.strength_areas_of_improvement),
        ("Goals",                                        fb.goals),
        ("Goals & Development Plan",                     fb.goals_development_plan),
        ("Behavioural & Cultural Fit",                   fb.behavioral_cultural_fit),
        ("Personal Background",                          fb.personal_background),
        ("Motivation for Change / Career Aspirations",   fb.motivation_for_change_career_aspirations),
        ("Achievement Orientation & Impact",             fb.achievement_orientation_impact),
        ("Stability / Reliability / Commitment",          fb.satbility_reliability_commitment),
        ("Comments & Overall Impression",                fb.comments),
        ("Behavioural Observations",                     fb.behavioral if is_valid_str(fb.behavioral) and str(fb.behavioral).strip() != "0" else None),
    ]

    notes_section = "".join(
        notes_block(label, val)
        for label, val in NOTES_FIELDS
        if is_valid_str(val) and str(val).strip() != "0"
    )

    html = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8">
<style>
    @page {{
        size: A4;
        margin: 12mm 15mm 20mm 15mm;
        @frame footer_frame {{
            -pdf-frame-content: footer_content;
            left: 15mm; right: 15mm; bottom: 5mm; height: 10mm;
        }}
    }}
    body {{
        font-family: Helvetica, Arial, sans-serif;
        font-size: 11px;
        color: #1e293b;
        background: #ffffff;
        margin: 0;
    }}
    table {{ border-collapse: collapse; width: 100%; }}
</style>
</head>
<body>

<!-- Footer -->
<div id="footer_content" style="text-align:center; font-size:9px; color:#94a3b8;
     border-top:1px solid #e2e8f0; padding-top:6px;">
    Knowcraft Analytics Private Limited &nbsp;|&nbsp; Confidential – HR Use Only
    &nbsp;|&nbsp; Generated on {created_str}
</div>

<!-- Header -->
<div style="text-align:center; margin-bottom:16px;">
    <div style="margin-bottom:8px;">{logo_tag}</div>
    <div style="font-size:18px; font-weight:700; color:#1e3a5f; margin-bottom:4px;">
        Interview Feedback Form
    </div>
    <div style="font-size:11px; color:#64748b; margin-bottom:10px;">
        Human Resources &nbsp;•&nbsp; Talent Acquisition
        &nbsp;&nbsp;
        <span style="background:#fef2f2; color:#991b1b; font-size:10px;
                     font-weight:700; padding:2px 8px; border:1px solid #fecaca;">
            CONFIDENTIAL
        </span>
    </div>
    <div style="border-bottom:2px solid #1e3a5f; width:100%;"></div>
</div>

<!-- Summary Card -->
<table width="100%" cellpadding="0" cellspacing="0" style="background:#f0f7ff; border-left:1px solid #bfdbfe;
              border-right:1px solid #bfdbfe;
              border-top:4px solid #1e3a5f; margin-bottom:16px;">
    {summary_card_html}
</table>

<!-- Hiring Recommendation -->
<div style="text-align:center; margin-bottom:16px;">
    <span style="display:inline-block; background:{badge_bg}; color:{badge_fg};
                 border:2px solid {badge_fg}; border-radius:6px;
                 padding:8px 24px; font-size:13px; font-weight:700;">
        Hiring Recommendation: {badge_label}
    </span>
</div>

<!-- Ratings Sections (Only rendered if evaluated in this round) -->
{core_ratings_table}
{leadership_ratings_table}

<!-- Candidate Profile (Only rendered if fields are filled) -->
{profile_table}

<!-- Notes & Observations (Only rendered if filled) -->
{notes_section}

<p style="font-size:10px; color:#64748b; margin-top:20px; text-align:center;">
    This document is auto-generated by the Knowcraft HRMS. For queries, contact HR.
</p>

</body>
</html>"""

    pdf_bytes = html_to_pdf(html)
    safe = candidate_name.replace(" ", "_").replace("/", "_")
    filename = f"Interview_Feedback_{fb.interview_round or 'round'}_{safe}.pdf"
    return (filename, pdf_bytes, "application/pdf")


# ─────────────────────────────────────────────────────────────────────────────
# Salary Annexure PDF (Matching ANNEXURE.pdf - 3 Pages)
# ─────────────────────────────────────────────────────────────────────────────

def _fmt_amt(val):
    if val is None:
        return "0"
    try:
        return f"{int(round(float(val))):,}"
    except (ValueError, TypeError):
        return str(val)

def generate_salary_annexure_pdf(annexure):
    """
    Generates a high-fidelity 3-page Salary Annexure PDF matching ANNEXURE.pdf.
    Page 1: Annexure A (Compensation & Benefits Statement, Fixed Pay, Statutory, Variable, CTC, Notes 1-3)
    Page 2: Notes 4-9, Flexible Benefit Plan (FBP) Structure Table I, Note 1
    Page 3: Notes 2-6 and separation policy
    Returns: (filename, bytes_content, mimetype)
    """
    import html as html_lib

    candidate = annexure.job_application
    candidate_name_raw = getattr(candidate, "candidate_name", None) or "Candidate"
    designation_raw = annexure.designation or (
        candidate.job.designation.name
        if candidate and candidate.job and candidate.job.designation
        else "Employee"
    )
    candidate_name = html_lib.escape(str(candidate_name_raw))
    designation = html_lib.escape(str(designation_raw))

    # FBP Breakdown (Table I) — computed first so fbp_m can fallback when basket_allowances is 0
    hra_m = float(annexure.hra or 0)
    hra_a = hra_m * 12

    child_edu_m = float(annexure.children_education_allowance or 0)
    child_edu_a = child_edu_m * 12

    internet_m = float(annexure.telephone_internet_allowance or 0)
    internet_a = internet_m * 12

    lta_m = float(annexure.leave_travel_allowance or 0)
    lta_a = lta_m * 12

    meal_m = float(annexure.meals_allowance or 0)
    meal_a = meal_m * 12

    conveyance_m = float(annexure.conveyance_allowance or 0)
    conveyance_a = conveyance_m * 12

    self_edu_m = float(annexure.books_periodicals or annexure.special_allowance or 0)
    self_edu_a = self_edu_m * 12

    total_fbp_m = hra_m + child_edu_m + internet_m + lta_m + meal_m + conveyance_m + self_edu_m

    # Amounts
    basic_m = float(annexure.basic_da or 0)
    basic_a = basic_m * 12

    fbp_m = float(annexure.basket_allowances or 0)
    if fbp_m == 0:
        fbp_m = total_fbp_m
    fbp_a = fbp_m * 12

    if total_fbp_m == 0:
        total_fbp_m = fbp_m
    total_fbp_a = total_fbp_m * 12

    gross_fixed_m = float(annexure.gross_monthly or (basic_m + fbp_m))
    gross_fixed_a = gross_fixed_m * 12

    emp_pf_m = float(annexure.employer_pf or 0)
    emp_pf_a = emp_pf_m * 12

    emp_esic_m = float(annexure.employer_esic or 0)
    emp_esic_a = emp_esic_m * 12

    statutory_total_m = emp_pf_m + emp_esic_m
    statutory_total_a = statutory_total_m * 12

    total_fixed_m = gross_fixed_m + statutory_total_m
    total_fixed_a = total_fixed_m * 12

    insurance_m = float(annexure.employer_insurance or 0)
    insurance_a = insurance_m * 12

    variable_m = float(annexure.employer_variable_component or 0)
    variable_a = variable_m * 12

    gratuity_m = float(annexure.employer_gratuity or 0)
    gratuity_a = gratuity_m * 12

    var_total_m = insurance_m + variable_m + gratuity_m
    var_total_a = var_total_m * 12

    ctc_a = float(annexure.ctc_annual or (total_fixed_a + var_total_a))
    ctc_m = ctc_a / 12 if ctc_a else 0

    def note_row(num, text):
        return (
            f'<tr>'
            f'<td width="4%" valign="top" style="width:4%; padding:2px 4px 2px 6px; border:0px none #ffffff;">{num}.</td>'
            f'<td width="96%" valign="top" style="width:96%; padding:2px 0; border:0px none #ffffff;">{text}</td>'
            f'</tr>'
        )

    html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
    @page {{
        size: A4;
        margin: 18mm 18mm 18mm 18mm;
    }}
    body {{
        font-family: Calibri, Arial, Helvetica, sans-serif;
        font-size: 9.5pt;
        color: #000000;
        line-height: 1.35;
        margin: 0;
        padding: 0;
    }}
    table.annex-table {{
        width: 94%;
        margin-left: 3%;
        border-collapse: collapse;
        margin-bottom: 10px;
        font-size: 9.2pt;
        table-layout: fixed;
    }}
    table.annex-table td, table.annex-table th {{
        border: 0.75px solid #000000;
        padding: 5px 8px;
        vertical-align: middle;
    }}
    .navy {{
        background-color: #163B63;
        color: #FFFFFF;
        font-weight: bold;
    }}
    .grey {{
        background-color: #D9D9D9;
        color: #000000;
        font-weight: bold;
    }}
    .center {{
        text-align: center;
    }}
    .bold {{
        font-weight: bold;
    }}
    .notes-block {{
        font-size: 9.2pt;
        line-height: 1.45;
        margin-top: 10px;
    }}
    table.notes-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 9.2pt;
        line-height: 1.4;
    }}
    table.notes-table td {{
        border: none;
    }}
    .page-break {{
        page-break-after: always;
    }}
</style>
</head>
<body>

<!-- ════════════════════════ PAGE 1 ════════════════════════ -->
<table class="annex-table" width="94%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 19%;">
        <col style="width: 39%;">
        <col style="width: 21%;">
        <col style="width: 21%;">
    </colgroup>
    <tr>
        <td colspan="4" class="navy center" style="font-size: 10.5pt; padding: 5px;">ANNEXURE &ndash; A</td>
    </tr>
    <tr>
        <td colspan="4" class="navy center" style="font-size: 9.8pt; text-decoration: underline; padding: 5px;">Compensation &amp; Benefits Statement*</td>
    </tr>
    <tr>
        <td rowspan="2" width="19%" class="grey center" style="width: 19%;">Employee Details</td>
        <td width="39%" class="center bold" style="width: 39%;">Name:</td>
        <td colspan="2" width="42%" class="center bold" style="width: 42%;">{candidate_name}</td>
    </tr>
    <tr>
        <td width="39%" class="center bold" style="width: 39%;">Designation:</td>
        <td colspan="2" width="42%" class="center bold" style="width: 42%;">{designation}</td>
    </tr>
    <tr>
        <td colspan="2" width="58%" class="grey center" style="width: 58%;">A. Fixed Pay Components</td>
        <td width="21%" class="grey center" style="width: 21%;">Monthly Amount</td>
        <td width="21%" class="grey center" style="width: 21%;">Annual Amount</td>
    </tr>
    <tr>
        <td rowspan="2" width="19%" class="grey center" style="width: 19%;">Fixed Pay<br>Components</td>
        <td width="39%" class="center" style="width: 39%;">Basic Salary (Incl. DA)</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(basic_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(basic_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Flexible Benefit Plan (FBP) (Table I)</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(fbp_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(fbp_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="58%" class="navy center" style="width: 58%;">Gross Fixed Compensation (A)</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(gross_fixed_m)}</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(gross_fixed_a)}</td>
    </tr>
</table>

<table class="annex-table" width="94%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 19%;">
        <col style="width: 39%;">
        <col style="width: 21%;">
        <col style="width: 21%;">
    </colgroup>
    <tr>
        <td colspan="2" width="58%" class="grey center" style="width: 58%;">B. Statutory Employer Contributions</td>
        <td width="21%" style="width: 21%; border-top: 0px solid #ffffff; border-right: 0px solid #ffffff; border-left: 0px solid #ffffff; border-bottom: 0.75px solid #000000; background-color: #ffffff;">&nbsp;</td>
        <td width="21%" style="width: 21%; border-top: 0px solid #ffffff; border-right: 0px solid #ffffff; border-left: 0px solid #ffffff; border-bottom: 0.75px solid #000000; background-color: #ffffff;">&nbsp;</td>
    </tr>
    <tr>
        <td rowspan="2" width="19%" class="grey center" style="width: 19%;">Statutory Employer<br>Contributions</td>
        <td width="39%" class="center" style="width: 39%;">Employer PF</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(emp_pf_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(emp_pf_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Employer ESIC</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(emp_esic_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(emp_esic_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="58%" class="center bold" style="width: 58%;">Total Statutory Employer Contributions (B)</td>
        <td width="21%" class="center bold" style="width: 21%;">{_fmt_amt(statutory_total_m)}</td>
        <td width="21%" class="center bold" style="width: 21%;">{_fmt_amt(statutory_total_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="58%" class="navy center" style="width: 58%;">C. Total Fixed Compensation (C = A+B)</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(total_fixed_m)}</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(total_fixed_a)}</td>
    </tr>
</table>

<table class="annex-table" width="94%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 19%;">
        <col style="width: 39%;">
        <col style="width: 21%;">
        <col style="width: 21%;">
    </colgroup>
    <tr>
        <td colspan="2" width="58%" class="grey center" style="width: 58%;">D. VARIABLE PAY &amp; EMPLOYEE BENEFITS</td>
        <td width="21%" style="width: 21%; border-top: 0px solid #ffffff; border-right: 0px solid #ffffff; border-left: 0px solid #ffffff; border-bottom: 0.75px solid #000000; background-color: #ffffff;">&nbsp;</td>
        <td width="21%" style="width: 21%; border-top: 0px solid #ffffff; border-right: 0px solid #ffffff; border-left: 0px solid #ffffff; border-bottom: 0.75px solid #000000; background-color: #ffffff;">&nbsp;</td>
    </tr>
    <tr>
        <td rowspan="3" width="19%" class="grey center" style="width: 19%;">Variable Pay &amp;<br>Employee Benefits</td>
        <td width="39%" class="center" style="width: 39%;">Insurance</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(insurance_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(insurance_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Variable Pay</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(variable_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(variable_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Gratuity</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(gratuity_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(gratuity_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="58%" class="navy center" style="width: 58%;">Total Variable Pay &amp; Employee Benefits (D)</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(var_total_m)}</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(var_total_a)}</td>
    </tr>
</table>

<table class="annex-table" width="94%" cellpadding="0" cellspacing="0" style="margin-bottom: 14px;">
    <colgroup>
        <col style="width: 58%;">
        <col style="width: 21%;">
        <col style="width: 21%;">
    </colgroup>
    <tr>
        <td width="58%" class="center bold" style="width: 58%;">Total Cost to the Company (E = C+D)</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(ctc_m)}</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(ctc_a)}</td>
    </tr>
</table>

<div class="notes-block">
    <div class="bold" style="margin-bottom: 6px;">Notes:</div>
    <table class="notes-table" width="100%" cellpadding="0" cellspacing="0">
        {note_row(1, "Gratuity is indicative in nature and payable subject to eligibility under applicable laws.")}
        {note_row(2, "TDS will be computed as per the income tax rule.")}
        {note_row(3, "All other terms and conditions of employment remain the same.")}
    </table>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 2 ════════════════════════ -->
<div class="notes-block" style="margin-top: 0;">
    <table class="notes-table" width="100%" cellpadding="0" cellspacing="0">
        {note_row(4, "Variable Pay is discretionary in nature and shall be payable subject to individual performance, Company performance, and applicable Company policies. Variable Pay will be released to those Crafters who are active Crafter (i.e., not resigned and not serving notice period).")}
        {note_row(5, "The retention benefits will be provided as per policy as communicated by HR from time to time.")}
        {note_row(6, "The Company reserves the right to revise or restructure compensation components and policies based on business or legal requirements.")}
        {note_row(7, "This letter is confidential and should be read along with the appointment letter and Company HR policies.")}
        {note_row(8, "This compensation structure does not guarantee continued employment or a fixed duration of employment.")}
    </table>
</div>

<div class="center bold" style="margin-top: 14px; margin-bottom: 10px; font-size: 9.8pt;">
    Break up of Flexible Compensation
</div>
<p style="font-size: 9.2pt; margin: 0 0 12px 0;">
    Along with your Basic Salary and Provident Fund (PF), the following components are available in a way best suited for availing tax benefits.
</p>

<table class="annex-table" width="94%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 19%;">
        <col style="width: 39%;">
        <col style="width: 21%;">
        <col style="width: 21%;">
    </colgroup>
    <tr>
        <td colspan="4" class="navy center" style="font-size: 9.8pt;">Table I</td>
    </tr>
    <tr>
        <td colspan="4" class="navy center" style="text-decoration: underline;">FLEXIBLE BENEFIT PLAN (FBP) STRUCTURE</td>
    </tr>
    <tr>
        <td width="19%" class="navy center" style="width: 19%;">&nbsp;</td>
        <td width="39%" class="navy center" style="width: 39%;">Description</td>
        <td width="21%" class="navy center" style="width: 21%;">Monthly Amount</td>
        <td width="21%" class="navy center" style="width: 21%;">Annual Amount</td>
    </tr>
    <tr>
        <td rowspan="7" width="19%" class="grey center" style="width: 19%;">FLEXIBLE BENEFIT<br>PLAN (FBP)</td>
        <td width="39%" class="center" style="width: 39%;">House Rent Allowance</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(hra_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(hra_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Children Education Allowance</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(child_edu_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(child_edu_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Internet Allowance</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(internet_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(internet_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Leave Travel Allowance</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(lta_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(lta_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Meal Coupon</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(meal_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(meal_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Conveyance Allowance</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(conveyance_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(conveyance_a)}</td>
    </tr>
    <tr>
        <td width="39%" class="center" style="width: 39%;">Self-Education Allowance</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(self_edu_m)}</td>
        <td width="21%" class="center" style="width: 21%;">{_fmt_amt(self_edu_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="58%" class="navy center" style="width: 58%;">Total FLEXIBLE BENEFIT PLAN (FBP)</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(total_fbp_m)}</td>
        <td width="21%" class="navy center" style="width: 21%;">{_fmt_amt(total_fbp_a)}</td>
    </tr>
</table>

<div class="notes-block">
    <table class="notes-table" width="100%" cellpadding="0" cellspacing="0">
        {note_row(1, "Indicative take-home pay may vary due to income tax deductions, statutory deductions, employee benefit selections, attendance adjustments, or changes in applicable laws.")}
    </table>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 3 ════════════════════════ -->
<div class="notes-block" style="margin-top: 0;">
    <table class="notes-table" width="100%" cellpadding="0" cellspacing="0">
        {note_row(2, "FBP reimbursements, except Conveyance Allowance and Self Education Allowance, may be claimed under the old tax regime subject to valid supporting documents and applicable tax laws.")}
        {note_row(3, "Meal coupon benefits shall be governed by applicable tax laws and Company policy and may be availed under both old and new tax regimes, subject to prevailing regulations.")}
        {note_row(4, "Flexible benefits, reimbursements, and allowances are subject to Company policy and applicable statutory/tax regulations.")}
        {note_row(5, "Any unclaimed FBP amounts may be treated as taxable income at the end of the financial year, in accordance with applicable tax laws.")}
        {note_row(6, "The Company does not guarantee tax savings under FBP, and Crafters are encouraged to consult a tax advisor for personalized guidance.")}
    </table>
    <p style="margin-top: 12px;">
        In the event of separation from the Company, eligibility for FBP reimbursements will be governed by Company policy.
    </p>
</div>

</body>
</html>"""

    pdf_bytes = html_to_pdf_modern(html)
    safe = candidate_name_raw.replace(" ", "_").replace("/", "_")
    filename = f"Salary_Annexure_{safe}.pdf"
    return (filename, pdf_bytes, "application/pdf")


# ─────────────────────────────────────────────────────────────────────────────
# Offer Letter PDF (Matching Offer Letter - Archit Jindal.pdf - 5 Pages)
# ─────────────────────────────────────────────────────────────────────────────

def compute_offer_compensation(annexure):
    """
    Compute monthly and annual compensation components from a SalaryAnnexure instance (or None).
    Falls back to summing employer/employee components when aggregate totals on the model are zero.
    """
    basic_m = float(annexure.basic_da or 0) if annexure else 0
    hra_m = float(annexure.hra or 0) if annexure else 0
    med_m = float(annexure.medical_allowance or 0) if annexure else 0
    lta_m = float(annexure.leave_travel_allowance or 0) if annexure else 0
    tel_m = float(annexure.telephone_internet_allowance or 0) if annexure else 0
    books_m = float(annexure.books_periodicals or 0) if annexure else 0
    uniform_m = float(annexure.uniform_allowance or 0) if annexure else 0
    driver_m = float(annexure.driver_salary or 0) if annexure else 0
    car_m = float(annexure.car_maintenance or 0) if annexure else 0
    meal_m = float(annexure.meals_allowance or 0) if annexure else 0
    special_m = float(annexure.special_allowance or 0) if annexure else 0
    child_edu_m = float(annexure.children_education_allowance or 0) if annexure else 0
    conveyance_m = float(annexure.conveyance_allowance or 0) if annexure else 0

    basket_m = float(annexure.basket_allowances or 0) if annexure else 0
    if basket_m == 0:
        basket_m = (
            hra_m + med_m + lta_m + tel_m + books_m + uniform_m
            + driver_m + car_m + meal_m + special_m + child_edu_m + conveyance_m
        )

    gross_m = float(annexure.gross_monthly or 0) if annexure else 0
    if gross_m == 0:
        gross_m = basic_m + basket_m

    emp_pf_m = float(annexure.employer_pf or 0) if annexure else 0
    emp_ins_m = float(annexure.employer_insurance or 0) if annexure else 0
    emp_var_m = float(annexure.employer_variable_component or 0) if annexure else 0
    emp_grat_m = float(annexure.employer_gratuity or 0) if annexure else 0
    emp_esic_m = float(annexure.employer_esic or 0) if annexure else 0

    emp_total_m = float(annexure.employer_total or 0) if annexure else 0
    if emp_total_m == 0:
        emp_total_m = emp_pf_m + emp_ins_m + emp_var_m + emp_grat_m + emp_esic_m

    ctc_a = float(annexure.ctc_annual or 0) if annexure else 0
    if ctc_a == 0:
        ctc_a = (gross_m + emp_total_m) * 12
    ctc_m = ctc_a / 12 if ctc_a else (gross_m + emp_total_m)

    ee_pt_m = float(annexure.employee_pt or 0) if annexure else 0
    ee_pf_m = float(annexure.employee_pf or 0) if annexure else 0
    ee_esic_m = float(annexure.employee_esic or 0) if annexure else 0

    ee_total_m = float(annexure.employee_total or 0) if annexure else 0
    if ee_total_m == 0:
        ee_total_m = ee_pt_m + ee_pf_m + ee_esic_m

    net_m = float(annexure.net_monthly or 0) if annexure else 0
    if net_m == 0:
        net_m = gross_m - ee_total_m

    return {
        "basic_m": basic_m, "basic_a": basic_m * 12,
        "hra_m": hra_m, "hra_a": hra_m * 12,
        "med_m": med_m, "med_a": med_m * 12,
        "lta_m": lta_m, "lta_a": lta_m * 12,
        "tel_m": tel_m, "tel_a": tel_m * 12,
        "books_m": books_m, "books_a": books_m * 12,
        "uniform_m": uniform_m, "uniform_a": uniform_m * 12,
        "driver_m": driver_m, "driver_a": driver_m * 12,
        "car_m": car_m, "car_a": car_m * 12,
        "meal_m": meal_m, "meal_a": meal_m * 12,
        "special_m": special_m, "special_a": special_m * 12,
        "child_edu_m": child_edu_m, "child_edu_a": child_edu_m * 12,
        "conveyance_m": conveyance_m, "conveyance_a": conveyance_m * 12,
        "basket_m": basket_m, "basket_a": basket_m * 12,
        "gross_m": gross_m, "gross_a": gross_m * 12,
        "emp_pf_m": emp_pf_m, "emp_pf_a": emp_pf_m * 12,
        "emp_ins_m": emp_ins_m, "emp_ins_a": emp_ins_m * 12,
        "emp_var_m": emp_var_m, "emp_var_a": emp_var_m * 12,
        "emp_grat_m": emp_grat_m, "emp_grat_a": emp_grat_m * 12,
        "emp_esic_m": emp_esic_m, "emp_esic_a": emp_esic_m * 12,
        "emp_total_m": emp_total_m, "emp_total_a": emp_total_m * 12,
        "ctc_m": ctc_m, "ctc_a": ctc_a,
        "ee_pt_m": ee_pt_m, "ee_pt_a": ee_pt_m * 12,
        "ee_pf_m": ee_pf_m, "ee_pf_a": ee_pf_m * 12,
        "ee_esic_m": ee_esic_m, "ee_esic_a": ee_esic_m * 12,
        "ee_total_m": ee_total_m, "ee_total_a": ee_total_m * 12,
        "net_m": net_m, "net_a": net_m * 12,
    }


def generate_offer_letter_pdf(
    candidate,
    annexure=None,
    reconfirmed_joining_date=None,
    branch_address=None,
    for_esign=False,
):
    """
    Generates a high-fidelity 5-page Offer Letter PDF matching Offer Letter - Archit Jindal.pdf.
    Page 1 & 2: Offer Letter with candidate details, terms, conditions, signature blocks
    Page 3: Annexure A (Candidate details, probation period [US Taxation: 6m, other: 3m], notice periods)
    Page 4: Joining Formalities checklist table & 10:30 AM reporting instructions
    Page 5: Annexure B (Statement of Remuneration & Benefits with full breakdown)
    Returns: (filename, bytes_content, mimetype)
    """
    import html as html_lib
    from .zoho_sign import resolve_branch_location

    if annexure is None:
        annexure = getattr(candidate, "salary_annexure", None)

    candidate_name_raw = getattr(candidate, "candidate_name", None) or "Candidate"
    designation_raw = (annexure.designation if annexure and annexure.designation else None) or (
        candidate.job.designation.name
        if candidate and candidate.job and candidate.job.designation
        else "Associate"
    )
    candidate_name = html_lib.escape(str(candidate_name_raw))
    designation = html_lib.escape(str(designation_raw))

    department_raw = ""
    try:
        department_raw = candidate.job.department.name or ""
    except Exception:
        pass
    department = html_lib.escape(str(department_raw))
    if department_raw:
        dept_suffix = f" ({department})" if "team" in department_raw.lower() else f" ({department} team)"
        position_with_dept = f"{designation}{dept_suffix}"
    else:
        position_with_dept = designation

    location_raw, resolved_branch_address_raw = resolve_branch_location(candidate, branch_address)
    location = html_lib.escape(str(location_raw))
    resolved_branch_address = html_lib.escape(str(resolved_branch_address_raw))

    # Address
    address_lines = []
    try:
        onboarding_form = getattr(candidate, "onboarding_form", None)
        if onboarding_form and onboarding_form.current_address:
            address_lines = [line.strip() for line in onboarding_form.current_address.splitlines() if line.strip()]
    except Exception:
        pass
    if not address_lines:
        loc = getattr(candidate, "location", None) or getattr(candidate, "address", None)
        if loc:
            address_lines = [str(loc).strip()]
        else:
            address_lines = ["India"]

    address_html = "<br>".join(html_lib.escape(line) for line in address_lines)

    # Dates
    from django.utils import timezone
    today = timezone.now().date()
    today_formatted = today.strftime("%B %d, %Y")

    joining_date_obj = reconfirmed_joining_date or candidate.joining_date or today
    if isinstance(joining_date_obj, str):
        try:
            from datetime import datetime
            joining_date_obj = datetime.strptime(joining_date_obj, "%Y-%m-%d").date()
        except Exception:
            pass
    joining_date_str = joining_date_obj.strftime("%B %d, %Y") if hasattr(joining_date_obj, "strftime") else str(joining_date_obj)

    # Probation rule from Workflow V2.xlsx:
    # US Taxation Team: 6 months, Other departments: 3 months
    dept_lower = department_raw.lower()
    if "taxation" in dept_lower or "tax" in dept_lower:
        probation_period = "6 months"
        probation_words = "six (6) months"
    else:
        probation_period = "3 months"
        probation_words = "three (3) months"

    comp = compute_offer_compensation(annexure)
    basic_m, basic_a = comp["basic_m"], comp["basic_a"]
    hra_m, hra_a = comp["hra_m"], comp["hra_a"]
    med_m, med_a = comp["med_m"], comp["med_a"]
    lta_m, lta_a = comp["lta_m"], comp["lta_a"]
    tel_m, tel_a = comp["tel_m"], comp["tel_a"]
    books_m, books_a = comp["books_m"], comp["books_a"]
    uniform_m, uniform_a = comp["uniform_m"], comp["uniform_a"]
    driver_m, driver_a = comp["driver_m"], comp["driver_a"]
    car_m, car_a = comp["car_m"], comp["car_a"]
    meal_m, meal_a = comp["meal_m"], comp["meal_a"]
    special_m, special_a = comp["special_m"], comp["special_a"]
    child_edu_m, child_edu_a = comp["child_edu_m"], comp["child_edu_a"]
    conveyance_m, conveyance_a = comp["conveyance_m"], comp["conveyance_a"]
    basket_m, basket_a = comp["basket_m"], comp["basket_a"]
    gross_m, gross_a = comp["gross_m"], comp["gross_a"]
    emp_pf_m, emp_pf_a = comp["emp_pf_m"], comp["emp_pf_a"]
    emp_ins_m, emp_ins_a = comp["emp_ins_m"], comp["emp_ins_a"]
    emp_var_m, emp_var_a = comp["emp_var_m"], comp["emp_var_a"]
    emp_grat_m, emp_grat_a = comp["emp_grat_m"], comp["emp_grat_a"]
    emp_esic_m, emp_esic_a = comp["emp_esic_m"], comp["emp_esic_a"]
    emp_total_m, emp_total_a = comp["emp_total_m"], comp["emp_total_a"]
    ctc_m, ctc_a = comp["ctc_m"], comp["ctc_a"]
    ee_pt_m, ee_pt_a = comp["ee_pt_m"], comp["ee_pt_a"]
    ee_pf_m, ee_pf_a = comp["ee_pf_m"], comp["ee_pf_a"]
    ee_esic_m, ee_esic_a = comp["ee_esic_m"], comp["ee_esic_a"]
    ee_total_m, ee_total_a = comp["ee_total_m"], comp["ee_total_a"]
    net_m, net_a = comp["net_m"], comp["net_a"]

    letterhead_path = _get_letterhead_path()
    letterhead_uri = _get_letterhead_data_uri()
    letterhead_img_html = (
        f'<img src="{letterhead_uri}" class="letterhead-bg" alt="">'
        if letterhead_uri
        else ""
    )

    date_line = "Date:" if for_esign else f"Date: {today_formatted}"

    def _build_html(bg_img_html):
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
    @page {{
        size: letter;
        margin: 0.90in 0.98in 1.22in 0.98in;
    }}
    body {{
        font-family: "Century Gothic", "CenturyGothic", "TeX Gyre Adventor", "URW Gothic", Arial, sans-serif;
        font-size: 11pt;
        color: #000000;
        line-height: 1.24;
        margin: 0;
        padding: 0;
        background-color: transparent;
    }}
    .letterhead-bg {{
        position: fixed;
        top: -0.90in;
        left: -0.98in;
        width: 8.5in;
        height: 11in;
        z-index: -1;
    }}
    p {{
        margin: 0 0 9.5pt 0;
        text-align: justify;
    }}
    .page-break {{
        page-break-after: always;
    }}
    .section-heading {{
        font-size: 12pt;
        font-weight: bold;
        text-decoration: underline;
        text-align: center;
        margin-top: 28pt;
        margin-bottom: 12pt;
    }}
    table.offer-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 11.5pt;
        margin-top: 0;
        margin-bottom: 10pt;
        table-layout: fixed;
        background-color: transparent;
    }}
    table.offer-table th, table.offer-table td {{
        border: 0.75pt solid #000000;
        padding: 5pt 8pt;
        vertical-align: middle;
        word-wrap: break-word;
    }}
    table.annex-a-table {{
        margin-top: 0;
        font-size: 12pt;
    }}
    table.annex-a-table td {{
        padding: 6.5pt 8pt;
    }}
    .navy-hdr {{
        background-color: #134F9D;
        color: #FFFFFF;
        font-weight: bold;
    }}
    .navy-sub {{
        background-color: #134F9D;
        color: #FFFFFF;
        font-weight: bold;
    }}
    .grey-side {{
        background-color: #C4C6C6;
        color: #000000;
        font-weight: bold;
        text-align: center;
        vertical-align: middle;
        padding: 2pt 3pt;
        font-size: 8pt;
        line-height: 1.15;
    }}
    .vertical-label {{
        font-size: 8pt;
        font-weight: bold;
        display: block;
        line-height: 1.15;
        text-align: center;
    }}
    .total-row {{
        background-color: #ECECEC;
        font-weight: bold;
    }}
    .text-right {{
        text-align: right;
    }}
    .text-center {{
        text-align: center;
    }}
    .bold {{
        font-weight: bold;
    }}
    table.remun-hdr {{
        width: 100%;
        border-collapse: collapse;
        font-size: 10.5pt;
        margin-top: 0;
        margin-bottom: 0;
        table-layout: fixed;
    }}
    table.remun-hdr td {{
        border: 0.75pt solid #000000;
        padding: 2pt 6pt;
        vertical-align: middle;
        line-height: 1.12;
    }}
    table.remun-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 9pt;
        margin-top: 0;
        margin-bottom: 3pt;
        table-layout: fixed;
    }}
    table.remun-table td, table.remun-table th {{
        border: 0.75pt solid #000000;
        border-top: none;
        padding: 1.3pt 5pt;
        vertical-align: middle;
        line-height: 1.1;
    }}
    .notes-b {{
        font-size: 8.5pt;
        line-height: 1.18;
        margin-top: 2pt;
    }}
    .notes-b ul {{
        margin: 1.5pt 0 0 0;
        padding-left: 16pt;
    }}
    .notes-b li {{
        margin-bottom: 0.5pt;
    }}
</style>
</head>
<body>
{bg_img_html}

<!-- ════════════════════════ PAGE 1 ════════════════════════ -->
<div style="margin-bottom: 10pt; font-size: 11pt;">
    {today_formatted}
</div>

<div style="margin-bottom: 16pt; line-height: 1.3; font-size: 11pt;">
    <strong>Mr./Ms. {candidate_name}</strong><br>
    {address_html}
</div>

<p>
    Knowcraft Analytics Private Limited (&ldquo;Company&rdquo;) is pleased to offer you the position of a <strong>{position_with_dept}</strong> based in <strong>{location}</strong>. We believe your skills and experience are an excellent match for our company and we are excited about the prospect of you joining our organization on <strong>{joining_date_str}</strong>. The detailed specification of your full-time employment is mentioned in Annexure A.
</p>

<p>
    A detailed role and responsibility for the position will be explained to you when you join us, and you will be required to enter into a detailed service agreement. Upon successful completion of your probationary period, you will be appointed as a permanent employee of the Company. Your probation period will be of <strong>{probation_words}</strong>, and you will be deemed to be on probation till you receive the letter of confirmation in writing from the management.
</p>

<p>
    Your total cost to the company (&ldquo;<strong>CTC</strong>&rdquo;) is <strong>Rs. {_fmt_amt(ctc_a)}/-</strong>. The details of your compensation breakdown, including benefits, if any, are provided in the attached <u>Annexure B</u>.
</p>

<p>
    This letter, along with the agreement setting out the terms and conditions of your employment to be entered into between you and the Company at the time of joining, will represent the entire agreement between you and the Company, and will supersede any and all prior representations or agreements, whether written or oral. This offer is contingent upon you agreeing to all such terms and conditions, including but not limited to any agreements relating to proprietary rights between you and the Company. This letter may not be modified or amended except by a written agreement signed by you and the Company.
</p>

<p>
    We wish to impress upon you that we do not want you to bring with you any confidential or proprietary material of any former employer, or to violate any other obligation to your former employers. Further, you represent that you are not subject to any restrictions that prevent you from working for the Company.
</p>

<p>
    This offer is conditional and is subject to receipt of a satisfactory report on all background checks including but not limited to your academic and professional qualification, experience, past employment details, references, and other matters.
</p>

<p>
    The present employment is offered to you based on information/particulars provided by you and in the event, if it is discovered at any stage that any information/ particulars and/or details provided by you are incorrect and /or any material information has been withheld/ suppressed, the offer and consequent appointment shall stand cancelled with immediate effect.
</p>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 2 ════════════════════════ -->
<p>
    The management further reserves the right to take recourse to any remedies available under the available laws in such an eventuality which may result in termination also.
</p>

<p>
    We request that you confirm your acceptance of this offer on or before <strong>48 hours</strong> as a token of your acceptance of the terms and conditions of your employment. Your signature below will acknowledge that you have read, understood, and agreed to the terms and conditions of this offer.
</p>

<p>
    Please note that the terms and conditions of your employment, including all elements of your compensation package, are completely confidential and are not to be disclosed to or discussed with anybody except your legal counsel, without appropriate authorization of the Company&rsquo;s management.
</p>

<p>
    We are pleased that you will be joining our team. Congratulations and welcome to Knowcraft.
</p>

<p style="margin: 22pt 0 32pt 0; text-align: left; font-size: 11pt; line-height: 1.35;">
    For <strong>Knowcraft Analytics Private Limited</strong>
</p>
<p style="margin: 0; text-align: left; font-size: 11pt; line-height: 1.35;">
    ______________________<br>
    Authorized Signatory<br>
    Knowcraft Analytics Private Limited
</p>

<p style="margin: 26pt 0 32pt 0; text-align: left; font-size: 11pt; line-height: 1.35;">
    Accepted and agreed to by:
</p>
<p style="margin: 0; text-align: left; font-size: 11pt; line-height: 1.35;">
    _______________________<br>
    {candidate_name}
</p>
<div style="margin-top: 8pt; font-size: 11pt;">{date_line}</div>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 3 ════════════════════════ -->
<p style="margin: 0 0 28pt 0; font-size: 1pt; line-height: 1pt;">&nbsp;</p>
<table class="offer-table annex-a-table" width="100%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 45%;">
        <col style="width: 55%;">
    </colgroup>
    <tr>
        <td colspan="2" bgcolor="#134F9D" class="navy-hdr text-center" style="background-color: #134F9D; color: #FFFFFF; font-weight: bold;">Annexure A</td>
    </tr>
    <tr>
        <td width="45%" class="bold" style="width: 45%;">Name:</td>
        <td width="55%" style="width: 55%;">{candidate_name}</td>
    </tr>
    <tr>
        <td width="45%" class="bold" style="width: 45%;">Designation:</td>
        <td width="55%" style="width: 55%;">{designation}</td>
    </tr>
    <tr>
        <td width="45%" class="bold" style="width: 45%;">Department:</td>
        <td width="55%" style="width: 55%;">{department}</td>
    </tr>
    <tr>
        <td width="45%" class="bold" style="width: 45%;">Date of Joining:</td>
        <td width="55%" style="width: 55%;">{joining_date_str}</td>
    </tr>
    <tr>
        <td width="45%" class="bold" style="width: 45%;">Office / Branch Address:</td>
        <td width="55%" style="width: 55%;">{resolved_branch_address}</td>
    </tr>
    <tr>
        <td width="45%" class="bold" style="width: 45%;">Probation Period:</td>
        <td width="55%" style="width: 55%;">{probation_period}</td>
    </tr>
    <tr>
        <td width="45%" class="bold" style="width: 45%;">Notice Period (On Probation):</td>
        <td width="55%" style="width: 55%;">1 Month</td>
    </tr>
    <tr>
        <td width="45%" class="bold" style="width: 45%;">Notice Period (After Confirmation):</td>
        <td width="55%" style="width: 55%;">2 Months</td>
    </tr>
</table>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 4 ════════════════════════ -->
<div class="section-heading">JOINING FORMALITIES</div>
<p style="text-align: left; font-size: 12pt; margin-bottom: 10pt;">
    As a part of joining formality, you are required to submit the list of documents given below:
</p>

<table class="offer-table" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom: 16pt; font-size: 11.5pt;">
    <colgroup>
        <col style="width: 72%;">
        <col style="width: 15.5%;">
        <col style="width: 12.5%;">
    </colgroup>
    <tr>
        <td colspan="3" bgcolor="#134F9D" class="navy-sub" style="background-color: #134F9D; color: #FFFFFF; font-weight: bold; font-size: 11pt;">Joining Checklist</td>
    </tr>
    <tr style="font-size: 11pt;">
        <td width="72%" style="width: 72%;">Documents Required</td>
        <td width="15.5%" class="text-center" style="width: 15.5%;">No. of Copies</td>
        <td width="12.5%" class="text-center" style="width: 12.5%;">Status</td>
    </tr>
    <tr><td width="72%" style="width: 72%;">Passport size color photo</td><td width="15.5%" class="text-center" style="width: 15.5%;">4</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Copy of passport</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Copy of PAN card</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Copy of Election card OR Driving License</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Copy of Aadhar Card</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Copy of all degree certificates</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Copy of all final year mark sheets</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Last 3 months payslip (If applicable)</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Copy of resignation letter (If applicable)</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
    <tr><td width="72%" style="width: 72%;">Copy of relieving letter/service certificate (If applicable)</td><td width="15.5%" class="text-center" style="width: 15.5%;">2</td><td width="12.5%" style="width: 12.5%;">&nbsp;</td></tr>
</table>

<p style="font-weight: bold; text-align: left; font-size: 11pt; margin-bottom: 12pt;">
    You are requested to report to the office on the first day ({joining_date_str}) at 10:30 AM.
</p>
<p style="text-align: left; font-size: 11pt;">
    If you wish to discuss any details of this offer, please feel free to contact us.
</p>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 5 ════════════════════════ -->
<table class="remun-hdr" width="100%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 13%;">
        <col style="width: 39%;">
        <col style="width: 48%;">
    </colgroup>
    <tr>
        <td colspan="3" class="text-center bold">ANNEXURE &ndash; B</td>
    </tr>
    <tr>
        <td colspan="3" class="text-center bold" style="text-decoration: underline;">Statement of Remuneration and Benefits</td>
    </tr>
    <tr>
        <td width="13%" style="width: 13%;">&nbsp;</td>
        <td width="39%" style="width: 39%;">Name:</td>
        <td width="48%" class="text-center bold" style="width: 48%; font-size: 10pt;">{candidate_name}</td>
    </tr>
    <tr>
        <td width="13%" style="width: 13%;">&nbsp;</td>
        <td width="39%" style="width: 39%;">Designation:</td>
        <td width="48%" class="text-center bold" style="width: 48%; font-size: 10pt;">{designation}</td>
    </tr>
</table>
<table class="remun-table" width="100%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 13%;">
        <col style="width: 39%;">
        <col style="width: 24%;">
        <col style="width: 24%;">
    </colgroup>
    <tr>
        <td colspan="2" width="52%" bgcolor="#134F9D" class="navy-sub" style="width: 52%; background-color: #134F9D; color: #FFFFFF; font-weight: bold; font-size: 10.5pt;">Details</td>
        <td width="24%" bgcolor="#134F9D" class="navy-sub" style="width: 24%; background-color: #134F9D; color: #FFFFFF; font-weight: bold; font-size: 10.5pt;">Monthly Amount</td>
        <td width="24%" bgcolor="#134F9D" class="navy-sub" style="width: 24%; background-color: #134F9D; color: #FFFFFF; font-weight: bold; font-size: 10.5pt;">Annual Amount</td>
    </tr>
    <tr>
        <td width="13%" style="width: 13%;">&nbsp;</td>
        <td width="39%" style="width: 39%;">Basic +DA</td>
        <td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(basic_m)}</td>
        <td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(basic_a)}</td>
    </tr>
    <tr>
        <td width="13%" style="width: 13%;">&nbsp;</td>
        <td width="39%" class="bold" style="width: 39%;">BASKET OF ALLOWANCES</td>
        <td width="24%" class="text-right bold" style="width: 24%;">{_fmt_amt(basket_m)}</td>
        <td width="24%" class="text-right bold" style="width: 24%;">{_fmt_amt(basket_a)}</td>
    </tr>
    <tr>
        <td rowspan="12" width="13%" bgcolor="#C4C6C6" class="grey-side" style="width: 13%; background-color: #C4C6C6; color: #000000; font-weight: bold; padding: 2pt 3pt;"><span class="vertical-label">Basket of<br>Allowances</span></td>
        <td width="39%" style="width: 39%;">HRA</td>
        <td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(hra_m)}</td>
        <td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(hra_a)}</td>
    </tr>
    <tr><td width="39%" style="width: 39%;">Medical Allowance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(med_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(med_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Leave Travel Allowance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(lta_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(lta_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Telephone / Internet Allowance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(tel_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(tel_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Books and Periodicals</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(books_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(books_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Uniform Allowance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(uniform_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(uniform_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Driver&rsquo;s Salary</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(driver_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(driver_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Car Maintenance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(car_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(car_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Meals Allowance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(meal_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(meal_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Special Allowance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(special_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(special_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Children Education Allowance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(child_edu_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(child_edu_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Conveyance Allowance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(conveyance_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(conveyance_a)}</td></tr>
    <tr>
        <td colspan="2" width="52%" bgcolor="#134F9D" class="navy-sub" style="width: 52%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">Gross</td>
        <td width="24%" bgcolor="#134F9D" class="navy-sub text-right" style="width: 24%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">{_fmt_amt(gross_m)}</td>
        <td width="24%" bgcolor="#134F9D" class="navy-sub text-right" style="width: 24%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">{_fmt_amt(gross_a)}</td>
    </tr>
    <tr>
        <td rowspan="6" width="13%" bgcolor="#C4C6C6" class="grey-side" style="width: 13%; background-color: #C4C6C6; color: #000000; font-weight: bold; padding: 2pt 3pt;"><span class="vertical-label">Employer<br>Contribution</span></td>
        <td width="39%" style="width: 39%;">PF</td>
        <td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_pf_m)}</td>
        <td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_pf_a)}</td>
    </tr>
    <tr><td width="39%" style="width: 39%;">Insurance</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_ins_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_ins_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Variable Component</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_var_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_var_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">Gratuity</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_grat_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_grat_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">ESIC (Gross*3.25%)</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_esic_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(emp_esic_a)}</td></tr>
    <tr>
        <td width="39%" bgcolor="#ECECEC" class="total-row" style="width: 39%; background-color: #ECECEC; font-weight: bold;">TOTAL</td>
        <td width="24%" bgcolor="#ECECEC" class="text-right total-row" style="width: 24%; background-color: #ECECEC; font-weight: bold;">{_fmt_amt(emp_total_m)}</td>
        <td width="24%" bgcolor="#ECECEC" class="text-right total-row" style="width: 24%; background-color: #ECECEC; font-weight: bold;">{_fmt_amt(emp_total_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="52%" bgcolor="#134F9D" class="navy-sub" style="width: 52%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">CTC</td>
        <td width="24%" bgcolor="#134F9D" class="navy-sub text-right" style="width: 24%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">{_fmt_amt(ctc_m)}</td>
        <td width="24%" bgcolor="#134F9D" class="navy-sub text-right" style="width: 24%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">{_fmt_amt(ctc_a)}</td>
    </tr>
    <tr>
        <td rowspan="4" width="13%" bgcolor="#C4C6C6" class="grey-side" style="width: 13%; background-color: #C4C6C6; color: #000000; font-weight: bold; padding: 2pt 3pt;"><span class="vertical-label">Employee<br>Contribution</span></td>
        <td width="39%" style="width: 39%;">PT</td>
        <td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(ee_pt_m)}</td>
        <td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(ee_pt_a)}</td>
    </tr>
    <tr><td width="39%" style="width: 39%;">PF</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(ee_pf_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(ee_pf_a)}</td></tr>
    <tr><td width="39%" style="width: 39%;">ESIC (Gross*0.75%)</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(ee_esic_m)}</td><td width="24%" class="text-right" style="width: 24%;">{_fmt_amt(ee_esic_a)}</td></tr>
    <tr>
        <td width="39%" bgcolor="#ECECEC" class="total-row" style="width: 39%; background-color: #ECECEC; font-weight: bold;">TOTAL</td>
        <td width="24%" bgcolor="#ECECEC" class="text-right total-row" style="width: 24%; background-color: #ECECEC; font-weight: bold;">{_fmt_amt(ee_total_m)}</td>
        <td width="24%" bgcolor="#ECECEC" class="text-right total-row" style="width: 24%; background-color: #ECECEC; font-weight: bold;">{_fmt_amt(ee_total_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="52%" bgcolor="#134F9D" class="navy-sub" style="width: 52%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">Net Salary</td>
        <td width="24%" bgcolor="#134F9D" class="navy-sub text-right" style="width: 24%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">{_fmt_amt(net_m)}</td>
        <td width="24%" bgcolor="#134F9D" class="navy-sub text-right" style="width: 24%; background-color: #134F9D; color: #FFFFFF; font-weight: bold;">{_fmt_amt(net_a)}</td>
    </tr>
</table>

<div class="notes-b">
    <strong style="text-decoration: underline;">Notes:</strong>
    <ul>
        <li>Gratuity payable as per Gratuity Act, 1972.</li>
        <li>TDS will be computed as per the income tax rule.</li>
        <li>Statutory compliance would be as per prevalent norms now or in future.</li>
        <li>Insurance will start on the successful completion of 45 days of your service.</li>
        <li>Variable Component will be paid based on performance to those crafters who are active (not resigned / not on notice period).</li>
        <li>This offer is issued as per the current wage structure at Knowcraft, the salary breakup will be revised upon implementation of the New Wage Code from April 2026.</li>
    </ul>
</div>

</body>
</html>"""

    try:
        if html_to_pdf_modern.__name__ != "html_to_pdf_modern":
            # Monkeypatched in tests (e.g. forced fallback to html_to_pdf)
            if html_to_pdf_modern is html_to_pdf:
                from reportlab.lib.pagesizes import letter
                raw_pdf = html_to_pdf(_build_html(""))
                pdf_bytes = _overlay_letterhead_pdf(raw_pdf, letterhead_path, for_esign=for_esign, pagesize=letter)
            else:
                pdf_bytes = html_to_pdf_modern(_build_html(letterhead_img_html))
        else:
            import weasyprint
            pdf_bytes = weasyprint.HTML(string=_build_html(letterhead_img_html)).write_pdf()
    except Exception:
        from reportlab.lib.pagesizes import letter
        raw_pdf = html_to_pdf(_build_html(""))
        pdf_bytes = _overlay_letterhead_pdf(raw_pdf, letterhead_path, for_esign=for_esign, pagesize=letter)

    safe = candidate_name_raw.replace(" ", "_").replace("/", "_")
    filename = f"Offer_Letter_{safe}.pdf"
    return (filename, pdf_bytes, "application/pdf")
