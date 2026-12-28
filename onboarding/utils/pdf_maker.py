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
from decimal import Decimal, ROUND_HALF_UP

# Structure.xlsx driven configuration (yellow cells = manual inputs)
# Grade-based FBP caps and designation → bonus rate mapping extracted from Structure.xlsx
GRADE_FBP_CAPS = {
    "A": {"max_ctc": 600100, "hra_of_basic": 0.5, "conveyance_cap": 0, "child_edu_cap": 0, "internet_cap": 0, "lta_of_basic": 0.0, "meal_cap": 0},
    "B": {"max_ctc": 1250100, "hra_of_basic": 0.5, "conveyance_cap": 2500, "child_edu_cap": 3000, "internet_cap": 500, "lta_of_basic": 0.08, "meal_cap": 0},
    "C": {"max_ctc": 2500100, "hra_of_basic": 0.5, "conveyance_cap": 5000, "child_edu_cap": 3000, "internet_cap": 1000, "lta_of_basic": 0.08, "meal_cap": 8000},
    "D": {"max_ctc": 4000100, "hra_of_basic": 0.5, "conveyance_cap": 10000, "child_edu_cap": 3000, "internet_cap": 1500, "lta_of_basic": 0.08, "meal_cap": 8000},
    "E": {"max_ctc": None, "hra_of_basic": 0.5, "conveyance_cap": 20000, "child_edu_cap": 3000, "internet_cap": 2500, "lta_of_basic": 0.08, "meal_cap": 8000},
}

BONUS_RATES_BY_DESIGNATION = {
    "Peon": 0.08,
    "Office Manager": 0.08,
    "Analyst": 0.08,
    "Associate": 0.08,
    "Advanced Associate": 0.08,
    "Advanced Analyst": 0.08,
    "Senior Associate": 0.08,
    "Senior Associate I": 0.08,
    "Senior Associate II": 0.08,
    "Senior Analyst I": 0.08,
    "Senior Analyst II": 0.08,
    "Team Lead": 0.08,
    "Assistant Manager": 0.08,
    "Associate Manager": 0.08,
    "Manager": 0.08,
    "Senior Manager": 0.15,
    "Associate Vice President": 0.2,
    "Senior Associate Vice President": 0.2,
    # default for unknown designations
}

_BONUS_RATES_LOWER = {
    **{k.lower(): v for k, v in BONUS_RATES_BY_DESIGNATION.items()},
    "avp": 0.2,
    "savp": 0.2,
}

DEFAULT_GENERAL_WORKING_HOURS = (
    "Your working hours shall be as per the Company’s policy and may be amended at the Company’s "
    "sole discretion, subject to applicable laws, with prior notice. You may be required to work "
    "additional hours on certain days, subject to applicable laws, with prior notice from the Company. "
    "Your shift timings will be communicated to you and specified in your employment agreement at "
    "the time of joining. The Company reserves the right to reschedule your shift timings at its "
    "sole discretion, upon prior notice.\n"
    "You may be required to report to the Company’s office from time to time, as per the operational "
    "requirements of the Company."
)

DEFAULT_US_WORKING_HOURS = (
    "Your working hours, shift timings and work arrangement [such as Work from Home (WFH), "
    "Work from Office (WFO) or Hybrid] shall be determined by the Company from time to time based "
    "on business and operational requirements. The Company reserves the right to revise your shift "
    "schedule including shifts extending up to 1:00 AM (IST), by providing at least 10 days prior "
    "notice. Your total scheduled working hours shall remain 9.5 hours per day, subject to applicable "
    "laws and Company policies. You may also be required to report to the office as directed by the "
    "Company."
)

def _excel_round(value):
    """Match Excel ROUND(value, 0), including half-up rounding."""
    return int(
        Decimal(str(value or 0)).quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP
        )
    )

def resolve_grade_from_ctc(ctc_annual):
    """Map annual CTC to Structure.xlsx Grade A-E."""
    ctc = max(0.0, float(ctc_annual or 0))
    if ctc < 600100:
        return "A"
    if ctc < 1250100:
        return "B"
    if ctc < 2500100:
        return "C"
    if ctc < 4000100:
        return "D"
    return "E"


# Structure_18.12.2026.xlsx bonus presets (H19:H23)
BONUS_RATE_PRESETS = (8, 12, 15, 20, 25)

MIN_MONTHLY_CTC_FOR_NO_PF = Decimal("25000")
MIN_ANNUAL_CTC_FOR_NO_PF = MIN_MONTHLY_CTC_FOR_NO_PF * Decimal("12")  # 300,000


def _to_bonus_ratio(raw_value, *, is_percent=False):
    """
    Parse a bonus rate input into a Decimal ratio (e.g. 0.08 for 8%, 0.105 for 10.5%).
    - If is_percent=True or string ends with '%': always divide by 100.
    - Else if numeric value > 1: treat as percentage and divide by 100.
    - Else (0 <= value <= 1): treat as ratio directly (e.g. 0.085 -> 8.5%).
    Raises ValueError on invalid/negative/>100% inputs.
    """
    s = str(raw_value).strip()
    if not s:
        return None
    has_pct_sign = s.endswith("%")
    if has_pct_sign:
        s = s[:-1].strip()
    try:
        dec = Decimal(s)
    except Exception as exc:
        raise ValueError(f"Invalid bonus rate '{raw_value}'. Expected a number or percentage.") from exc
    if dec.is_nan() or dec.is_infinite():
        raise ValueError(f"Invalid bonus rate '{raw_value}'.")
    if is_percent or has_pct_sign or dec > Decimal("1"):
        if dec < Decimal("0") or dec > Decimal("100"):
            raise ValueError("Bonus rate percentage must be between 0 and 100.")
        return dec / Decimal("100")
    if dec < Decimal("0"):
        raise ValueError("Bonus rate must be between 0 and 100%.")
    return dec


def resolve_effective_bonus_rate(
    designation=None,
    custom_bonus_rate=None,
    bonus_rate=None,
    bonus_rate_percent=None,
):
    """
    Resolve effective variable bonus ratio:
    - Uses explicit override when any of bonus_rate_percent / custom_bonus_rate / bonus_rate is provided.
    - Otherwise falls back to resolve_designation_bonus_rate(designation).
    Returns (ratio_decimal, is_custom).
    """
    if bonus_rate_percent is not None and str(bonus_rate_percent).strip() != "":
        ratio = _to_bonus_ratio(bonus_rate_percent, is_percent=True)
        if ratio is not None:
            return ratio, True
    for candidate in (custom_bonus_rate, bonus_rate):
        if candidate is not None and str(candidate).strip() != "":
            ratio = _to_bonus_ratio(candidate, is_percent=False)
            if ratio is not None:
                return ratio, True
    return Decimal(str(resolve_designation_bonus_rate(designation))), False


def get_bonus_rate_options():
    """Return Structure_18.12.2026.xlsx bonus presets (On Gross % -> On CTC %)."""
    options = []
    for pct in BONUS_RATE_PRESETS:
        ratio = Decimal(str(pct)) / Decimal("100")
        on_ctc = (Decimal("1") - Decimal("1") / (Decimal("1") + ratio)) * Decimal("100")
        options.append({
            "label": f"{pct}%",
            "on_gross_percent": float(pct),
            "on_gross_ratio": float(ratio),
            "on_ctc_percent": float(on_ctc.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)),
        })
    return options


def resolve_designation_bonus_rate(designation=None):
    """Return variable bonus ratio for a designation per Structure.xlsx (defaults to 0.08)."""
    key = " ".join(str(designation or "").strip().lower().split())
    return _BONUS_RATES_LOWER.get(key, 0.08)


def normalize_pf_mode(pf_mode=None, include_pf=True):
    """Normalize PF calculation mode ('pf_25k', 'full_pf', 'no_pf')."""
    if not include_pf:
        return "no_pf"
    raw = str(pf_mode or "").strip().lower().replace("-", "_").replace(" ", "_")
    if raw in ("no_pf", "na", "n/a", "not_applicable", "none", "off", "0", "false"):
        return "no_pf"
    if raw in ("full_pf", "full", "standard"):
        return "full_pf"
    if raw in ("pf_25k", "pf", "structure", "3000"):
        return "pf_25k"
    return "pf_25k"


def validate_pf_mode_for_ctc(ctc_annual, pf_mode=None, include_pf=True):
    """
    Validate PF mode against Structure_18.12.2026.xlsx rules.
    Blocks selecting 'No PF' / 'NA' when monthly CTC is below ₹25,000
    (annual CTC below ₹3,00,000).
    """
    resolved = normalize_pf_mode(pf_mode=pf_mode, include_pf=include_pf)
    if resolved == "no_pf" and ctc_annual is not None:
        try:
            ctc_dec = Decimal(str(ctc_annual))
        except Exception:
            return resolved
        if ctc_dec > Decimal("0") and ctc_dec < MIN_ANNUAL_CTC_FOR_NO_PF:
            raise ValueError(
                "Cannot select 'No PF' (NA) when monthly CTC is less than ₹25,000 "
                "(annual CTC below ₹3,00,000). PF is mandatory as per Structure rules."
            )
    return resolved


_DEPARTMENT_PROBATION_MONTHS = {
    "hr and administration": 3,
    "internal accounts": 3,
    "investment banking": 3,
    "information technology": 3,
    "marketing": 3,
    "operations": 3,
    "us taxation": 6,
    "us accounts": 3,
    "valuation": 3,
}


def resolve_probation_period(department="", team=""):
    """
    Return (probation_period, probation_words) for a department/team.
    Only US Taxation has a 6-month probation; all other departments default to 3 months.
    """
    dept_key = " ".join(str(department or "").strip().lower().split())
    team_key = " ".join(str(team or "").strip().lower().split())
    months = _DEPARTMENT_PROBATION_MONTHS.get(dept_key)
    if months is None:
        if "us tax" in dept_key or "us tax" in team_key:
            months = 6
        else:
            months = 3
    if months == 6:
        return "6 Months", "6 (six) months"
    return "3 Months", "3 (three) months"


def resolve_department_annexure_profile(department="", team="", designation=""):
    """
    Resolve department-level rules (US Taxation: 6m probation; other departments: 3m probation)
    for annexure and offer-letter defaults: variant, probation period/words, notice periods, working hours.
    """
    dept_clean = str(department or "").strip()
    team_clean = str(team or "").strip()
    is_us = _is_us_offer_variant(dept_clean, team_clean, str(designation or "").strip())
    variant = "us_accounts" if is_us else "general"
    probation_period, probation_words = resolve_probation_period(dept_clean, team_clean)
    return {
        "department": dept_clean,
        "variant": variant,
        "probation_period": probation_period,
        "probation_words": probation_words,
        "notice_period_probation": "1 Month",
        "notice_period_confirmation": "2 Months",
        "reporting_time": "10:30 AM",
        "working_hours_text": DEFAULT_US_WORKING_HOURS if is_us else DEFAULT_GENERAL_WORKING_HOURS,
        "bonus_rate": resolve_designation_bonus_rate(designation),
    }


def get_annexure_calculation_metadata(
    ctc_annual,
    grade=None,
    designation=None,
    department=None,
    pf_mode=None,
    include_pf=True,
    team="",
    bonus_rate=None,
    custom_bonus_rate=None,
    bonus_rate_percent=None,
):
    """Return effective Grade, Bonus Rate, PF mode, and Department profile for CTC calculation."""
    raw_grade = str(grade or "").strip()
    if not raw_grade or raw_grade.lower() == "auto":
        effective_grade = resolve_grade_from_ctc(ctc_annual)
    else:
        effective_grade = raw_grade.upper() if raw_grade.upper() in GRADE_FBP_CAPS else resolve_grade_from_ctc(ctc_annual)
    profile = resolve_department_annexure_profile(department=department, team=team, designation=designation)
    effective_bonus_dec, is_custom_bonus = resolve_effective_bonus_rate(
        designation=designation,
        custom_bonus_rate=custom_bonus_rate,
        bonus_rate=bonus_rate,
        bonus_rate_percent=bonus_rate_percent,
    )
    applied_bonus_dec = (
        Decimal("1") - Decimal("1") / (Decimal("1") + effective_bonus_dec)
    )
    profile["bonus_rate"] = float(effective_bonus_dec)
    return {
        "grade": effective_grade,
        "pf_mode": normalize_pf_mode(pf_mode=pf_mode, include_pf=include_pf),
        "bonus_rate_percent": float((effective_bonus_dec * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "applied_bonus_rate": float(applied_bonus_dec.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)),
        "applied_bonus_percent": float((applied_bonus_dec * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)),
        "is_custom_bonus_rate": is_custom_bonus,
        "bonus_rate_options": get_bonus_rate_options(),
        **profile,
    }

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
        raise Exception(f"PDF generation error using xhtml2pdf: {pisa_status.err}")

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


def _render_letterhead_html_pdf(
    html_without_bg,
    html_with_bg,
    for_esign=False,
    pagesize=None,
):
    """Render HTML to PDF with Knowcraft letterhead using WeasyPrint or xhtml2pdf fallback."""
    target_pagesize = pagesize or letter
    letterhead_path = _get_letterhead_path()
    # For Zoho Sign (for_esign=True), always composite the letterhead as a true bottom
    # PDF layer beneath transparent content so PDF viewers / Zoho Sign never mask or
    # slice the watermark with white HTML block backgrounds.
    if for_esign:
        try:
            raw_pdf = html_to_pdf_modern(html_without_bg)
        except Exception:
            raw_pdf = html_to_pdf(html_without_bg)
        return _overlay_letterhead_pdf(
            raw_pdf, letterhead_path, for_esign=for_esign, pagesize=target_pagesize
        )
    try:
        if html_to_pdf_modern.__name__ != "html_to_pdf_modern":
            if html_to_pdf_modern is html_to_pdf:
                raw_pdf = html_to_pdf(html_without_bg)
                return _overlay_letterhead_pdf(
                    raw_pdf, letterhead_path, for_esign=for_esign, pagesize=target_pagesize
                )
            return html_to_pdf_modern(html_with_bg)
        import weasyprint
        return weasyprint.HTML(string=html_with_bg).write_pdf()
    except Exception:
        raw_pdf = html_to_pdf(html_without_bg)
        return _overlay_letterhead_pdf(
            raw_pdf, letterhead_path, for_esign=for_esign, pagesize=target_pagesize
        )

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


def generate_offer_letter(candidate, annexure=None, reconfirmed_joining_date=None, branch_address=None, for_preview=True):
    """
    Returns the **personalized PDF** version of the new Final Offer Letter
    (US Accounts vs General wording, 6m vs 3m probation, Mr./Ms. from gender,
    branch address from interview location/short-name matching).

    The @Final Offer Letter_*.docx files are the source for the HTML templates
    used by generate_offer_letter_pdf — preview always serves PDF so the
    frontend viewer can open it reliably (no more "We can't open this file").
    """
    # Always use the V2 PDF generator for preview/sending (matches new templates exactly)
    # for_preview parameter is kept for backwards compatibility but is ignored.
    return generate_offer_letter_pdf(
        candidate,
        annexure=annexure,
        reconfirmed_joining_date=reconfirmed_joining_date,
        branch_address=branch_address,
    )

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
    notice_prob  = clean_val(p.get("notice_period_probation"))
    notice_conf  = clean_val(p.get("notice_period_confirmation"))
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
    {info_row("Notice Period (On Probation)", notice_prob, alt=True)}
    {info_row("Notice Period (After Confirmation)", notice_conf)}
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

def allocate_fbp_components(basic_da, fbp_m=None, grade=None):
    """
    Structure.xlsx Table I calculation.

    D28: HRA
    D29: Children Education
    D30: Internet
    D31: LTA
    D32: Meals
    D33: Conveyance
    D34: Self-Education
    D35: Total FBP

    Important:
    Only HRA, LTA and Self-Education are calculated
    dynamically from the available FBP.

    Other components use grade-based lookup values.
    """

    basic_val = max(Decimal("0"), Decimal(str(basic_da or 0)))
    rem = max(Decimal("0"), Decimal(str(basic_val if fbp_m is None else (fbp_m or 0))))

    # Resolve grade using existing configuration.
    grade_key = str(grade or "D").strip().upper()

    if grade_key.startswith("GRADE "):
        grade_key = grade_key[6:].strip()

    config = GRADE_FBP_CAPS.get(
        grade_key,
        GRADE_FBP_CAPS["D"]
    )

    # D28: HRA (clamped >= 0 and <= rem)
    hra_m = max(0, _excel_round(
        min(
            basic_val * Decimal(str(config["hra_of_basic"])),
            rem
        )
    ))
    left = max(Decimal("0"), rem - Decimal(hra_m))

    # D29: Children Education (clamped to remaining FBP pool)
    child_edu_m = max(0, _excel_round(min(Decimal(str(config["child_edu_cap"])), left)))
    left = max(Decimal("0"), left - Decimal(child_edu_m))

    # D30: Internet (clamped to remaining FBP pool)
    tel_m = max(0, _excel_round(min(Decimal(str(config["internet_cap"])), left)))
    left = max(Decimal("0"), left - Decimal(tel_m))

    # D32: Meals (clamped to remaining FBP pool)
    meal_m = max(0, _excel_round(min(Decimal(str(config["meal_cap"])), left)))
    left = max(Decimal("0"), left - Decimal(meal_m))

    # D33: Conveyance (clamped to remaining FBP pool)
    conveyance_m = max(0, _excel_round(min(Decimal(str(config["conveyance_cap"])), left)))
    left = max(Decimal("0"), left - Decimal(conveyance_m))

    # D31: LTA — Structure_18.12.2026.xlsx:
    # ROUND(MIN(XLOOKUP*D6, N31=15000, D7 - SUM(D28:D30, D32:D33)), 0)
    lta_m = max(0, _excel_round(
        min(
            basic_val * Decimal(str(config["lta_of_basic"])),
            Decimal("15000"),
            left
        )
    ))

    # D34: Self-Education / Special Allowance (non-negative residual)
    special_m = max(0, _excel_round(
        rem
        - Decimal(hra_m)
        - Decimal(child_edu_m)
        - Decimal(tel_m)
        - Decimal(lta_m)
        - Decimal(meal_m)
        - Decimal(conveyance_m)
    ))

    # D35: Total FBP
    basket_m = _excel_round(
        sum(
            Decimal(v)
            for v in (
                hra_m,
                child_edu_m,
                tel_m,
                lta_m,
                meal_m,
                conveyance_m,
                special_m,
            )
        )
    )

    return {
        "hra": hra_m,
        "children_education_allowance": child_edu_m,
        "telephone_internet_allowance": tel_m,
        "leave_travel_allowance": lta_m,
        "meals_allowance": meal_m,
        "conveyance_allowance": conveyance_m,
        "special_allowance": special_m,
        "books_periodicals": 0,
        "medical_allowance": 0,
        "uniform_allowance": 0,
        "driver_salary": 0,
        "car_maintenance": 0,
        "basket_allowances": basket_m,
    }


def calculate_salary_annexure_from_ctc(
    ctc_annual,
    grade=None,
    designation=None,
    department=None,
    insurance=None,
    include_pf=True,
    include_pt=True,
    pf_mode=None,
    bonus_rate=None,
    custom_bonus_rate=None,
    bonus_rate_percent=None,
):
    """
    Structure.xlsx based salary calculation.
    Preserves existing output keys and employee deduction logic.
    Uses Excel ROUND behavior and iterative PF calculation.
    """
    import math

    zero_keys = [
        "ctc_annual", "ctc_monthly", "basic_da", "basket_allowances",
        "gross_monthly", "hra", "children_education_allowance",
        "telephone_internet_allowance", "leave_travel_allowance",
        "meals_allowance", "conveyance_allowance", "special_allowance",
        "books_periodicals", "medical_allowance", "uniform_allowance",
        "driver_salary", "car_maintenance", "employer_pf",
        "employer_esic", "employer_insurance",
        "employer_variable_component", "employer_gratuity",
        "employer_total", "employee_pf", "employee_pt",
        "employee_esic", "employee_total", "net_monthly",
    ]

    ctc_a_in = max(Decimal("0"), Decimal(str(ctc_annual or 0)))

    if ctc_a_in <= 0:
        return {k: 0 for k in zero_keys}

    # 1. Grade: existing resolver
    if grade is not None and str(grade).strip().lower() == "auto":
        grade = resolve_grade_from_ctc(float(ctc_a_in))

    # 2. Monthly CTC: Excel I5 = I4 / 12
    ctc_m = ctc_a_in / Decimal("12")

    # 3. Variable Pay: Excel D18 = ROUND(I5 * I12, 0)
    # Supports custom bonus rate override (Excel presets or arbitrary decimal %).
    bonus_rate_dec, _is_custom_bonus = resolve_effective_bonus_rate(
        designation=designation,
        custom_bonus_rate=custom_bonus_rate,
        bonus_rate=bonus_rate,
        bonus_rate_percent=bonus_rate_percent,
    )

    applied_bonus = (
        Decimal("1")
        - Decimal("1") / (Decimal("1") + bonus_rate_dec)
    )

    emp_var_m = _excel_round(ctc_m * applied_bonus)

    # 4. Insurance: Excel D17 is a manual input.
    # Preserve existing application defaults when not supplied.
    if insurance is None:
        emp_ins_m = 400  # Default from Structure.xlsx
    else:
        emp_ins_m = max(0, _excel_round(insurance))

    # 5. Gratuity: Excel D19
    gratuity_base = (
        (ctc_m - Decimal(emp_var_m) - Decimal(emp_ins_m))
        / (Decimal("1") + Decimal("0.0481") / Decimal("2"))
        * Decimal("0.5")
        * Decimal("0.0481")
    )

    minimum_gratuity = Decimal("22500") * Decimal("0.0481")

    emp_grat_m = _excel_round(
        max(gratuity_base, minimum_gratuity)
    )

    # 6. Benefits: Excel D20 = ROUND(SUM(D17:D19), 0)
    emp_benefits_m = _excel_round(
        emp_ins_m + emp_var_m + emp_grat_m
    )

    # 7. Fixed compensation:
    # E14 = ROUND(I4 - E20, 0)
    # D14 = E14 / 12

    fixed_annual = _excel_round(
        ctc_a_in - Decimal(emp_benefits_m * 12)
    )

    fixed_c_m = Decimal(fixed_annual) / Decimal("12")

    # 8. Basic: Excel D6
    basic_m = _excel_round(
        max(
            Decimal("22500"),
            Decimal(_excel_round(fixed_c_m * Decimal("0.50")))
        )
    )

    # 9. Employer ESIC: Excel D12
    if basic_m > 21000:
        emp_esic_m = 0
    else:
        emp_esic_m = _excel_round(
            Decimal(basic_m) * Decimal("0.0325")
        )

    # 10. PF: Structure_18.12.2026.xlsx D11
    # =ROUND(IF(I6="Full PF",D6*12%,
    #           IF(I6="PF",MIN(25000,D8-D28-D33)*12%,
    #              IF(I6="NA",IF(D8-D28-D33>25000,0,(D8-D28-D33)*12%),0))),0)
    resolved_pf_mode = normalize_pf_mode(pf_mode=pf_mode, include_pf=include_pf)
    if resolved_pf_mode == "full_pf":
        emp_pf_m = _excel_round(
            Decimal(str(basic_m)) * Decimal("0.12")
        )
    elif resolved_pf_mode in ("pf_25k", "no_pf"):
        emp_pf_m = 0
        seen_pf = set()
        for _ in range(100):
            fbp_guess = _excel_round(
                fixed_c_m
                - Decimal(basic_m)
                - Decimal(emp_pf_m)
                - Decimal(emp_esic_m)
            )
            fbp_guess_clamped = max(0, fbp_guess)
            guess_fbp = allocate_fbp_components(
                basic_m,
                fbp_guess_clamped,
                grade=grade
            )
            # If basic floor exceeds fixed pay, use available gross so PF wage stays accurate.
            effective_basic_guess = (
                basic_m if fbp_guess >= 0 else max(0, _excel_round(fixed_c_m - Decimal(emp_pf_m) - Decimal(emp_esic_m)))
            )
            gross_guess = effective_basic_guess + fbp_guess_clamped

            pf_wage = max(
                Decimal("0"),
                Decimal(gross_guess)
                - Decimal(guess_fbp["hra"])
                - Decimal(guess_fbp["conveyance_allowance"])
            )

            if resolved_pf_mode == "pf_25k":
                next_pf = _excel_round(min(Decimal("25000"), pf_wage) * Decimal("0.12"))
            else:
                # I6 = "NA": mandatory PF applies whenever D8 - D28 - D33 <= 25,000
                next_pf = 0 if pf_wage > Decimal("25000") else _excel_round(pf_wage * Decimal("0.12"))

            if next_pf == emp_pf_m or next_pf in seen_pf:
                emp_pf_m = next_pf
                break
            seen_pf.add(emp_pf_m)
            emp_pf_m = next_pf
    else:
        emp_pf_m = 0

    # 11. Final FBP: Excel D7
    # Guard against negative FBP when ₹22,500 basic floor exceeds low monthly fixed pay.
    fbp_m_raw = _excel_round(
        fixed_c_m
        - Decimal(basic_m)
        - Decimal(emp_pf_m)
        - Decimal(emp_esic_m)
    )
    if fbp_m_raw < 0:
        basic_m = max(0, _excel_round(fixed_c_m - Decimal(emp_pf_m) - Decimal(emp_esic_m)))
        emp_esic_m = 0 if basic_m > 21000 else _excel_round(Decimal(basic_m) * Decimal("0.0325"))
        basic_m = max(0, _excel_round(fixed_c_m - Decimal(emp_pf_m) - Decimal(emp_esic_m)))
        fbp_m = 0
    else:
        fbp_m = fbp_m_raw

    # 12. Final Table I allocation
    fbp = allocate_fbp_components(
        basic_m,
        fbp_m,
        grade=grade
    )

    # 13. Gross Fixed: Excel D8
    gross_m = basic_m + fbp_m

    # 14. Employer total: Excel D13 + D20
    employer_stat_m = emp_pf_m + emp_esic_m

    employer_total_m = (
        employer_stat_m + emp_benefits_m
    )

    # 15. Total CTC: Excel D22 and E22
    ctc_monthly_out = _excel_round(
        fixed_c_m + Decimal(emp_benefits_m)
    )

    ctc_annual_out = ctc_monthly_out * 12

    # 16. Employee deductions
    # Preserve existing application rules.

    ee_pf_m = emp_pf_m
    ee_esic_m = (
        math.ceil(Decimal(gross_m) * Decimal("0.0075"))
        if emp_esic_m > 0 else 0
    )

    ee_pt_m = (
        200 if include_pt and gross_m >= 12000 else 0
    )

    ee_total_m = (
        ee_pf_m + ee_pt_m + ee_esic_m
    )

    net_m = max(
        0,
        gross_m - ee_total_m
    )

    return {
        "ctc_annual": int(ctc_annual_out),
        "ctc_monthly": int(ctc_monthly_out),
        "basic_da": int(basic_m),
        **fbp,
        "gross_monthly": int(gross_m),
        "employer_pf": int(emp_pf_m),
        "employer_esic": int(emp_esic_m),
        "employer_insurance": int(emp_ins_m),
        "employer_variable_component": int(emp_var_m),
        "employer_gratuity": int(emp_grat_m),
        "employer_total": int(employer_total_m),
        "employee_pf": int(ee_pf_m),
        "employee_pt": int(ee_pt_m),
        "employee_esic": int(ee_esic_m),
        "employee_total": int(ee_total_m),
        "net_monthly": int(net_m),
    }


def reconcile_salary_annexure_instance(annexure, save=False):
    """
    Reconcile aggregate fields (`basket_allowances`, `gross_monthly`, `employer_total`,
    `employee_total`, `ctc_annual`, `net_monthly`, plus missing FBP breakdown) on a
    SalaryAnnexure instance so DB and PDFs are mathematically consistent.
    """
    from decimal import Decimal

    comp = compute_offer_compensation(annexure)
    field_map = {
        "basic_da": comp["basic_m"],
        "hra": comp["hra_m"],
        "children_education_allowance": comp["child_edu_m"],
        "telephone_internet_allowance": comp["tel_m"],
        "leave_travel_allowance": comp["lta_m"],
        "meals_allowance": comp["meal_m"],
        "conveyance_allowance": comp["conveyance_m"],
        "books_periodicals": comp["books_m"],
        "special_allowance": comp["special_m"],
        "basket_allowances": comp["basket_m"],
        "gross_monthly": comp["gross_m"],
        "employer_pf": comp["emp_pf_m"],
        "employer_esic": comp["emp_esic_m"],
        "employer_insurance": comp["emp_ins_m"],
        "employer_variable_component": comp["emp_var_m"],
        "employer_gratuity": comp["emp_grat_m"],
        "employer_total": comp["emp_total_m"],
        "employee_pf": comp["ee_pf_m"],
        "employee_pt": comp["ee_pt_m"],
        "employee_esic": comp["ee_esic_m"],
        "employee_total": comp["ee_total_m"],
        "net_monthly": comp["net_m"],
        "ctc_annual": comp["ctc_a"],
    }
    changed = []
    for attr, val in field_map.items():
        if hasattr(annexure, attr):
            dec_val = Decimal(str(round(float(val), 2)))
            cur_val = getattr(annexure, attr, None)
            if cur_val is None or Decimal(str(round(float(cur_val), 2))) != dec_val:
                setattr(annexure, attr, dec_val)
                changed.append(attr)

    if save and changed and hasattr(annexure, "save"):
        annexure.save(update_fields=changed)
    return changed


DEFAULT_SALARY_ANNEXURE_MAIN_NOTES = (
    "Gratuity is indicative in nature. Eligibility and payment subject to the Code on Social Security, 2020 upon the end of employment after completion of at least five years of continuous employment.",
    "All payments are subject to deduction of taxes / statutory contributions such as TDS, PF, ESI etc. as per applicable laws. Income Tax shall be deducted at source, wherever applicable.",
    "Variable Pay is discretionary in nature and shall be payable subject to individual performance, Company performance, and applicable Company policies. Variable Pay will be released to those Crafters who are active Crafter (i.e., not resigned and not serving notice period) as on April 30, 2027.",
    "The retention benefits will be provided as per policy as communicated by HRD from time to time.",
    "The Company reserves the right to revise or restructure compensation components and policies based on business or legal requirements.",
    "Salary information is strictly confidential and should not be shared. This letter should be read along with the Company HRD policies.",
    "This compensation structure does not guarantee continued employment or a fixed duration of employment.",
    "The employee shall become eligible for insurance coverage upon the successful completion of 45 days of service from the date of joining. The benefits are as follows:",
)

DEFAULT_SALARY_ANNEXURE_FBP_NOTES = (
    "Indicative take-home pay may vary due to income tax deductions, statutory deductions, employee benefit selections, attendance adjustments, or changes in applicable laws.",
    "FBP reimbursements, except Conveyance Allowance and Self Education Allowance, may be claimed under the old tax regime subject to valid supporting documents and applicable tax laws.",
    "Meal coupon benefits shall be governed by applicable tax laws and Company policy and may be availed under both old and new tax regimes, subject to prevailing regulations.",
    "Flexible benefits, reimbursements, and allowances are subject to Company policy and applicable statutory/tax regulations.",
    "Any unclaimed FBP amounts may be treated as taxable income at the end of the financial year, in accordance with applicable tax laws.",
    "The Company does not guarantee tax savings under FBP, and Crafters are encouraged to consult a tax advisor for personalized guidance.",
)

DEFAULT_SALARY_ANNEXURE_SEPARATION_NOTE = (
    "In the event of separation from the Company, eligibility for FBP reimbursements will be governed by Company policy and applicable cut-off timelines."
)

DEFAULT_OFFER_ANNEXURE_MAIN_NOTES = (
    "Gratuity is indicative in nature. Eligibility and payment subject to the Code on Social Security, 2020 upon the end of employment after completion of at least five years of continuous employment.",
    "All payments are subject to deduction of taxes / statutory contributions such as TDS, PF, ESI etc. as per applicable laws. Income Tax shall be deducted at source, wherever applicable.",
    "Variable Pay is discretionary in nature and shall be payable subject to individual performance, Company performance, and applicable Company policies. Variable Pay will be released to those employees who are active employee (i.e., not resigned and not serving notice period) as on April 30, 2027.",
    "The retention benefits will be provided as per policy as communicated by HRD from time to time.",
    "The Company reserves the right to revise or restructure compensation components and policies based on business or legal requirements.",
    "Salary information is strictly confidential and should not be shared. This letter should be read along with the employment agreement and Company HRD policies.",
    "This compensation structure does not guarantee continued employment or a fixed duration of employment.",
    "The employee shall become eligible for insurance coverage upon the successful completion of 45 days of service from the date of joining. The benefits are as follows:",
)

DEFAULT_OFFER_ANNEXURE_FBP_NOTES = (
    "Indicative take-home pay may vary due to income tax deductions, statutory deductions, employee benefit selections, attendance adjustments, or changes in applicable laws.",
    "FBP reimbursements, except Conveyance Allowance and Self Education Allowance, may be claimed under the old tax regime subject to valid supporting documents and applicable tax laws.",
    "Meal coupon benefits shall be governed by applicable tax laws and Company policy and may be availed under both old and new tax regimes, subject to prevailing regulations.",
    "Flexible benefits, reimbursements, and allowances are subject to Company policy and applicable statutory/tax regulations.",
    "Any unclaimed FBP amounts may be treated as taxable income at the end of the financial year, in accordance with applicable tax laws.",
    "The Company does not guarantee tax savings under FBP, and employees are encouraged to consult a tax advisor for personalized guidance.",
    "In the event of separation from the Company, eligibility for FBP reimbursements will be governed by Company policy and applicable cut-off timelines.",
)


def get_default_annexure_notes():
    """Return default customizable note templates for Salary Annexure and Offer Letter Annexure C."""
    return {
        "salary_annexure": {
            "main_notes": list(DEFAULT_SALARY_ANNEXURE_MAIN_NOTES),
            "fbp_notes": list(DEFAULT_SALARY_ANNEXURE_FBP_NOTES),
            "separation_note": DEFAULT_SALARY_ANNEXURE_SEPARATION_NOTE,
        },
        "offer": {
            "main_notes": list(DEFAULT_OFFER_ANNEXURE_MAIN_NOTES),
            "fbp_notes": list(DEFAULT_OFFER_ANNEXURE_FBP_NOTES),
        },
    }


def _clean_note_items(raw_notes):
    """Normalize a list, JSON string, or newline-separated text into clean note strings."""
    if raw_notes is None:
        return None
    if isinstance(raw_notes, str):
        stripped = raw_notes.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            try:
                import json
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    raw_notes = parsed
            except Exception:
                pass
        if isinstance(raw_notes, str):
            return [line.strip() for line in stripped.splitlines() if line.strip()]
    if not isinstance(raw_notes, (list, tuple)):
        raise ValueError("Annexure note lists must be an array of strings or newline-separated text.")
    cleaned = []
    for item in raw_notes:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("body") or item.get("note") or "").strip()
        elif item is None:
            text = ""
        else:
            text = str(item).strip()
        if text:
            cleaned.append(text)
    return cleaned


def normalize_custom_annexure_notes(raw_value):
    """
    Validate and normalize customizable annexure notes payloads into canonical JSON shape:
      {"main_notes": [...], "fbp_notes": [...], "extra_notes": [...], "separation_note": "..."}
    Returns None when uncustomized / cleared.
    """
    if raw_value is None:
        return None
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if not stripped:
            return None
        import json
        try:
            raw_value = json.loads(stripped)
        except Exception:
            lines = [line.strip() for line in stripped.splitlines() if line.strip()]
            return {"main_notes": lines} if lines else None

    if isinstance(raw_value, (list, tuple)):
        items = _clean_note_items(raw_value)
        return {"main_notes": items}

    if not isinstance(raw_value, dict):
        raise ValueError("custom_annexure_notes must be a JSON object or list of note strings.")

    normalized = {}
    for key in ("main_notes", "annexure_notes", "main", "notes"):
        if key in raw_value:
            val = raw_value.get(key)
            if val is not None:
                normalized["main_notes"] = _clean_note_items(val)
            break

    for key in ("fbp_notes", "fbp"):
        if key in raw_value:
            val = raw_value.get(key)
            if val is not None:
                normalized["fbp_notes"] = _clean_note_items(val)
            break

    if "extra_notes" in raw_value and raw_value.get("extra_notes") is not None:
        normalized["extra_notes"] = _clean_note_items(raw_value.get("extra_notes"))

    if "separation_note" in raw_value and raw_value.get("separation_note") is not None:
        normalized["separation_note"] = str(raw_value.get("separation_note")).strip()

    return normalized or None


def resolve_annexure_notes(annexure=None, variant="offer", extra_data=None, joining_bonus=0):
    """
    Resolve effective main, FBP, and extra annexure notes for a candidate's SalaryAnnexure.
    Runtime overrides in `extra_data` take precedence over persisted `custom_annexure_notes`
    and `annexure.notes`, falling back to document defaults when uncustomized.
    """
    is_offer = variant == "offer"
    default_main = list(DEFAULT_OFFER_ANNEXURE_MAIN_NOTES if is_offer else DEFAULT_SALARY_ANNEXURE_MAIN_NOTES)
    default_fbp = list(DEFAULT_OFFER_ANNEXURE_FBP_NOTES if is_offer else DEFAULT_SALARY_ANNEXURE_FBP_NOTES)

    stored = None
    try:
        stored = normalize_custom_annexure_notes(getattr(annexure, "custom_annexure_notes", None))
    except ValueError:
        stored = None

    runtime = None
    if isinstance(extra_data, dict):
        if "custom_annexure_notes" in extra_data:
            try:
                runtime = normalize_custom_annexure_notes(extra_data.get("custom_annexure_notes"))
            except ValueError:
                runtime = None
        shorthand_keys = ("main_notes", "annexure_notes", "main", "fbp_notes", "fbp", "extra_notes", "separation_note")
        shorthand_payload = {k: extra_data[k] for k in shorthand_keys if k in extra_data}
        if shorthand_payload:
            try:
                shorthand_norm = normalize_custom_annexure_notes(shorthand_payload)
            except ValueError:
                shorthand_norm = None
            if shorthand_norm:
                runtime = {**(runtime or {}), **shorthand_norm}

    has_custom_main = (
        (runtime is not None and "main_notes" in runtime)
        or (stored is not None and "main_notes" in stored)
    )
    has_custom_fbp = (
        (runtime is not None and "fbp_notes" in runtime)
        or (stored is not None and "fbp_notes" in stored)
    )

    if runtime is not None and "main_notes" in runtime:
        main_notes = list(runtime["main_notes"])
    elif stored is not None and "main_notes" in stored:
        main_notes = list(stored["main_notes"])
    else:
        main_notes = default_main

    if runtime is not None and "fbp_notes" in runtime:
        fbp_notes = list(runtime["fbp_notes"])
    elif stored is not None and "fbp_notes" in stored:
        fbp_notes = list(stored["fbp_notes"])
    else:
        fbp_notes = default_fbp

    if runtime is not None and "extra_notes" in runtime:
        extra_notes = list(runtime["extra_notes"])
    elif stored is not None and "extra_notes" in stored:
        extra_notes = list(stored["extra_notes"])
    else:
        extra_notes = []

    raw_text_notes = (
        extra_data.get("notes")
        if isinstance(extra_data, dict) and "notes" in extra_data
        else getattr(annexure, "notes", None)
    )
    if raw_text_notes:
        for line in str(raw_text_notes).splitlines():
            clean_line = line.strip()
            if clean_line and clean_line not in extra_notes and clean_line not in main_notes:
                extra_notes.append(clean_line)

    joining_bonus_note = ""
    if joining_bonus > 0 and not any("joining bonus" in n.lower() for n in main_notes):
        joining_bonus_note = (
            f"<strong>Joining Bonus:</strong> You will be eligible for a joining bonus of "
            f"<strong>Rs. {_fmt_amt(joining_bonus)}/-</strong> upon successful completion of 6 (six) months of service, "
            f"subject to being an active Employee on the date of disbursement. In the event that you resign from the "
            f"Company or your employment is terminated for any reason within 12 (twelve) months of your Joining Date, "
            f"the joining bonus shall be recoverable in full, and you shall be required to repay the entire amount to "
            f"the Company."
        )

    separation_note = ""
    if not is_offer:
        if runtime is not None and "separation_note" in runtime:
            separation_note = runtime["separation_note"]
        elif stored is not None and "separation_note" in stored:
            separation_note = stored["separation_note"]
        elif not has_custom_fbp:
            separation_note = DEFAULT_SALARY_ANNEXURE_SEPARATION_NOTE

    return {
        "main_notes": main_notes,
        "fbp_notes": fbp_notes,
        "extra_notes": extra_notes,
        "joining_bonus_note": joining_bonus_note,
        "separation_note": separation_note,
        "has_custom_main": has_custom_main,
        "has_custom_fbp": has_custom_fbp,
        "is_customized": bool(has_custom_main or has_custom_fbp or extra_notes),
    }


def _render_note_rows_html(items, start_index=1, td_num_style=None, td_body_style=None, html_lib_mod=None):
    """Render sequentially numbered <tr> rows for annexure/FBP notes tables."""
    import html as _html_lib

    esc = (html_lib_mod or _html_lib).escape
    num_style = td_num_style or 'width:4%; padding:2px 4px 2px 6px; border:0px none #ffffff;'
    body_style = td_body_style or 'width:96%; padding:2px 0; border:0px none #ffffff;'
    rows = []
    for offset, entry in enumerate(items):
        idx = start_index + offset
        if isinstance(entry, tuple):
            text, is_raw_html = entry
        else:
            text, is_raw_html = entry, False
        body = text if is_raw_html else esc(str(text))
        rows.append(
            f'<tr>'
            f'<td width="4%" valign="top" style="{num_style}">{idx}.</td>'
            f'<td width="96%" valign="top" style="{body_style}">{body}</td>'
            f'</tr>'
        )
    return "\n        ".join(rows)


_DEFAULT_OFFICE_ADDRESS = (
    "14th Floor, 1410, West Wing, Venus Stratum, Jhansi Ki Rani, "
    "B/h GSRTC Bus Stop, Nehrunagar Ahmedabad \u2013 380015, Gujarat, India"
)

_DEFAULT_INSURANCE_COVERAGE = (300000, 500000, 500000)

# Mapping from normalized designation name -> (Group Medical, Group Personal Accident, Group Term Life)
# Source: Insurance.xlsx
_DESIGNATION_INSURANCE_COVERAGE = {
    "peon": (300000, 500000, 500000),
    "office manager": (300000, 500000, 500000),
    "analyst": (300000, 500000, 500000),
    "associate": (300000, 500000, 500000),
    "advanced associate": (300000, 500000, 500000),
    "advanced analyst": (300000, 500000, 500000),
    "senior associate": (300000, 500000, 500000),
    "senior associate i": (300000, 500000, 500000),
    "senior associate ii": (300000, 500000, 500000),
    "senior analyst i": (300000, 500000, 500000),
    "senior analyst ii": (300000, 500000, 500000),
    "team lead": (300000, 500000, 500000),
    "assistant manager": (300000, 500000, 500000),
    "associate manager": (300000, 500000, 500000),
    "manager": (300000, 500000, 500000),
    "senior manager": (300000, 500000, 4000000),
    "associate vice president": (500000, 500000, 4000000),
    "senior associate vice president": (500000, 500000, 4000000),
    "vice president": (1000000, 500000, 4000000),
}


def resolve_insurance_coverage(designation=None):
    """Return (group_medical, group_personal_accident, group_term_life) for a designation."""
    key = " ".join(str(designation or "").strip().lower().split())
    medical, accident, life = _DESIGNATION_INSURANCE_COVERAGE.get(
        key, _DEFAULT_INSURANCE_COVERAGE
    )
    return {
        "group_medical": medical,
        "group_personal_accident": accident,
        "group_term_life": life,
    }


def _build_insurance_benefits_table_html(designation=None):
    """Build the 3-row Insurance Coverage table using designation-based limits from Insurance.xlsx."""
    cov = resolve_insurance_coverage(designation)
    return f"""<table class="ins-table" width="90%" cellpadding="0" cellspacing="0">
    <colgroup><col style="width: 72%;"><col style="width: 28%;"></colgroup>
    <tr><td width="72%" style="width: 72%;">Group Medical Insurance: You are covered to the extent of</td><td width="28%" style="width: 28%;">Rs. {cov['group_medical']}</td></tr>
    <tr><td width="72%" style="width: 72%;">Group Personal Accident Insurance: You are covered to the extent of</td><td width="28%" style="width: 28%;">Rs. {cov['group_personal_accident']}</td></tr>
    <tr><td width="72%" style="width: 72%;">Group Term Life Insurance: You are insured to the extent of</td><td width="28%" style="width: 28%;">Rs. {cov['group_term_life']}</td></tr>
</table>"""


_INSURANCE_BENEFITS_TABLE_HTML = _build_insurance_benefits_table_html()


def _split_notes_around_insurance(entries):
    """Split note entries around the insurance-eligibility note so the 3-row table renders right after it."""
    ins_split_idx = None
    for idx, (entry_text, _is_html) in enumerate(entries):
        lowered = entry_text.lower()
        if "benefits are as follows" in lowered or "insurance coverage" in lowered:
            ins_split_idx = idx
            break
    if ins_split_idx is not None:
        return entries[: ins_split_idx + 1], entries[ins_split_idx + 1 :], True
    return entries, [], False


def _build_sa_annex_a_table_html(
    candidate_name,
    designation,
    department,
    joining_date_str,
    reg_addr,
    probation_period,
    notice_probation,
    notice_confirmation,
    table_class="annex-a-table",
):
    """Build Annexure A employment details summary table matching Final SA_General / Final SA_US Taxation."""
    return f"""<table class="{table_class}" width="100%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 42%;">
        <col style="width: 58%;">
    </colgroup>
    <tr>
        <td colspan="2" width="100%" bgcolor="#153D64" class="navy-cell text-center" style="width:100%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">Annexure A</td>
    </tr>
    <tr><td class="bold">Designation:</td><td>{designation}</td></tr>
    <tr><td class="bold">Department:</td><td>{department}</td></tr>
    <tr><td class="bold">Date of Joining:</td><td>{joining_date_str}</td></tr>
    <tr><td class="bold">Registered Office Address:</td><td>{reg_addr}</td></tr>
    <tr><td class="bold">Probation Period:</td><td>{probation_period}</td></tr>
    <tr><td class="bold">Notice Period (On Probation):</td><td>{notice_probation}</td></tr>
    <tr><td class="bold">Notice Period (After Confirmation):</td><td>{notice_confirmation}</td></tr>
</table>"""


def _build_sa_compensation_table_html(title_label, candidate_name, designation, comp, table_class="annex-c-table"):
    """Build Compensation & Benefits Statement table with exact #153D64 / #BFBFBF / #C5C6C6 SA palette."""
    stat_m, stat_a = comp["stat_b_m"], comp["stat_b_a"]
    total_fixed_m, total_fixed_a = comp["total_fixed_m"], comp["total_fixed_a"]
    var_total_m, var_total_a = comp["var_d_m"], comp["var_d_a"]

    return f"""<table class="{table_class}" width="100%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 24%;">
        <col style="width: 36%;">
        <col style="width: 20%;">
        <col style="width: 20%;">
    </colgroup>
    <tr>
        <td colspan="4" width="100%" bgcolor="#153D64" class="navy-cell text-center" style="width:100%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{title_label}</td>
    </tr>
    <tr>
        <td colspan="4" width="100%" bgcolor="#153D64" class="navy-cell text-center" style="width:100%;background-color:#153D64;color:#FFFFFF;font-weight:bold;text-decoration:underline;">Compensation &amp; Benefits Statement*</td>
    </tr>
    <tr>
        <td rowspan="2" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width:24%;background-color:#C5C6C6;color:#000000;font-weight:bold;">Employee Details</td>
        <td width="36%" class="text-center bold" style="width:36%;">Name:</td>
        <td colspan="2" width="40%" class="text-center bold" style="width:40%;">{candidate_name}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center bold" style="width:36%;">Designation:</td>
        <td colspan="2" width="40%" class="text-center bold" style="width:40%;">{designation}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width:60%;background-color:#BFBFBF;color:#000000;font-weight:bold;">A. Fixed Pay Components</td>
        <td width="20%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width:20%;background-color:#BFBFBF;color:#000000;font-weight:bold;">Monthly Amount</td>
        <td width="20%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width:20%;background-color:#BFBFBF;color:#000000;font-weight:bold;">Annual Amount</td>
    </tr>
    <tr>
        <td rowspan="2" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width:24%;background-color:#C5C6C6;color:#000000;font-weight:bold;">Fixed Pay Components</td>
        <td width="36%" class="text-center" style="width:36%;">Basic Salary (Incl. DA)</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["basic_m"])}</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["basic_a"])}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width:36%;">Flexible Benefit Plan (FBP) (Table I)</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["total_fbp_m"])}</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["total_fbp_a"])}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#153D64" class="navy-cell text-center" style="width:60%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">Gross Fixed Compensation (A)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(comp["gross_m"])}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(comp["gross_a"])}</td>
    </tr>
    <tr>
        <td colspan="4" style="border-left:none;border-right:none;height:5pt;padding:0;line-height:5pt;background-color:#FFFFFF;">&nbsp;</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width:60%;background-color:#BFBFBF;color:#000000;font-weight:bold;">B. Statutory Employer Contributions</td>
        <td width="20%" class="text-center" style="width:20%;border-top:none;border-right:none;border-left:none;background-color:#FFFFFF;">&nbsp;</td>
        <td width="20%" class="text-center" style="width:20%;border-top:none;border-right:none;border-left:none;background-color:#FFFFFF;">&nbsp;</td>
    </tr>
    <tr>
        <td rowspan="2" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width:24%;background-color:#C5C6C6;color:#000000;font-weight:bold;">Statutory Employer Contributions</td>
        <td width="36%" class="text-center" style="width:36%;">Employer PF</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_pf_m"])}</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_pf_a"])}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width:36%;">Employer ESIC</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_esic_m"])}</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_esic_a"])}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" class="text-center bold" style="width:60%;">Total Statutory Employer Contributions (B)</td>
        <td width="20%" class="text-center bold" style="width:20%;">{_fmt_amt(stat_m)}</td>
        <td width="20%" class="text-center bold" style="width:20%;">{_fmt_amt(stat_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#153D64" class="navy-cell text-center" style="width:60%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">C. Total Fixed Compensation (C = A+B)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(total_fixed_m)}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(total_fixed_a)}</td>
    </tr>
    <tr>
        <td colspan="4" style="border-left:none;border-right:none;height:5pt;padding:0;line-height:5pt;background-color:#FFFFFF;">&nbsp;</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width:60%;background-color:#BFBFBF;color:#000000;font-weight:bold;">D. VARIABLE PAY &amp; EMPLOYEE BENEFITS</td>
        <td width="20%" class="text-center" style="width:20%;border-top:none;border-right:none;border-left:none;background-color:#FFFFFF;">&nbsp;</td>
        <td width="20%" class="text-center" style="width:20%;border-top:none;border-right:none;border-left:none;background-color:#FFFFFF;">&nbsp;</td>
    </tr>
    <tr>
        <td rowspan="3" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width:24%;background-color:#C5C6C6;color:#000000;font-weight:bold;">Variable Pay &amp; Employee Benefits</td>
        <td width="36%" class="text-center" style="width:36%;">Insurance</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_ins_m"])}</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_ins_a"])}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width:36%;">Variable Pay</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_var_m"])}</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_var_a"])}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width:36%;">Gratuity</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_grat_m"])}</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["emp_grat_a"])}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#153D64" class="navy-cell text-center" style="width:60%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">Total Variable Pay &amp; Employee Benefits (D)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(var_total_m)}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(var_total_a)}</td>
    </tr>
    <tr>
        <td colspan="4" style="border-left:none;border-right:none;height:5pt;padding:0;line-height:5pt;background-color:#FFFFFF;">&nbsp;</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" class="text-center bold" style="width:60%;">Total Cost to the Company (E = C+D)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(comp["ctc_m"])}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(comp["ctc_a"])}</td>
    </tr>
</table>"""


def _build_sa_fbp_table_html(comp, table_class="annex-c-table"):
    """Build Table I FLEXIBLE BENEFIT PLAN (FBP) STRUCTURE matching Final SA_*.docx."""
    return f"""<table class="{table_class}" width="100%" cellpadding="0" cellspacing="0" style="font-size: 8.8pt; margin-bottom: 8pt;">
    <colgroup>
        <col style="width: 24%;">
        <col style="width: 36%;">
        <col style="width: 20%;">
        <col style="width: 20%;">
    </colgroup>
    <tr><td colspan="4" bgcolor="#153D64" class="navy-cell text-center" style="background-color:#153D64;color:#FFFFFF;font-weight:bold;">Table I</td></tr>
    <tr><td colspan="4" bgcolor="#153D64" class="navy-cell text-center" style="background-color:#153D64;color:#FFFFFF;font-weight:bold;text-decoration:underline;">FLEXIBLE BENEFIT PLAN (FBP) STRUCTURE</td></tr>
    <tr>
        <td width="24%" bgcolor="#153D64" class="navy-cell text-center" style="width:24%;background-color:#153D64;color:#FFFFFF;">&nbsp;</td>
        <td width="36%" bgcolor="#153D64" class="navy-cell text-center" style="width:36%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">Description</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">Monthly Amount</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">Annual Amount</td>
    </tr>
    <tr>
        <td rowspan="7" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width:24%;background-color:#C5C6C6;color:#000000;font-weight:bold;">FLEXIBLE BENEFIT PLAN (FBP)</td>
        <td width="36%" class="text-center" style="width:36%;">House Rent Allowance</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["hra_m"])}</td>
        <td width="20%" class="text-center" style="width:20%;">{_fmt_amt(comp["hra_a"])}</td>
    </tr>
    <tr><td class="text-center">Children Education Allowance</td><td class="text-center">{_fmt_amt(comp["child_edu_m"])}</td><td class="text-center">{_fmt_amt(comp["child_edu_a"])}</td></tr>
    <tr><td class="text-center">Internet Allowance</td><td class="text-center">{_fmt_amt(comp["tel_m"])}</td><td class="text-center">{_fmt_amt(comp["tel_a"])}</td></tr>
    <tr><td class="text-center">Leave Travel Allowance</td><td class="text-center">{_fmt_amt(comp["lta_m"])}</td><td class="text-center">{_fmt_amt(comp["lta_a"])}</td></tr>
    <tr><td class="text-center">Meal Coupon</td><td class="text-center">{_fmt_amt(comp["meal_m"])}</td><td class="text-center">{_fmt_amt(comp["meal_a"])}</td></tr>
    <tr><td class="text-center">Conveyance Allowance</td><td class="text-center">{_fmt_amt(comp["conveyance_m"])}</td><td class="text-center">{_fmt_amt(comp["conveyance_a"])}</td></tr>
    <tr><td class="text-center">Self-Education Allowance</td><td class="text-center">{_fmt_amt(comp["table1_self_edu_m"])}</td><td class="text-center">{_fmt_amt(comp["table1_self_edu_a"])}</td></tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#153D64" class="navy-cell text-center" style="width:60%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">Total FLEXIBLE BENEFIT PLAN (FBP)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(comp["total_fbp_m"])}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width:20%;background-color:#153D64;color:#FFFFFF;font-weight:bold;">{_fmt_amt(comp["total_fbp_a"])}</td>
    </tr>
</table>"""


def _build_main_notes_block_html(resolved_notes, html_lib_mod=None, designation=None):
    """Build Notes section + inline 3-row Insurance Coverage table + optional Joining Bonus note."""
    import html as _html_lib

    esc = (html_lib_mod or _html_lib).escape
    entries = [(text, False) for text in resolved_notes["main_notes"]]
    if resolved_notes.get("joining_bonus_note"):
        entries.append((resolved_notes["joining_bonus_note"], True))
    for extra_line in resolved_notes.get("extra_notes", []):
        entries.append((extra_line, False))

    pre_entries, post_entries, has_ins = _split_notes_around_insurance(entries)
    num_style = 'width:4%; padding:2pt 4pt 2pt 2pt; border:none; vertical-align:top;'
    body_style = 'width:96%; padding:2pt 0; border:none; vertical-align:top; text-align:justify;'

    pre_html = _render_note_rows_html(
        pre_entries, start_index=1, td_num_style=num_style, td_body_style=body_style, html_lib_mod=html_lib_mod
    )
    post_html = _render_note_rows_html(
        post_entries,
        start_index=1 + len(pre_entries),
        td_num_style=num_style,
        td_body_style=body_style,
        html_lib_mod=html_lib_mod,
    )
    ins_html = _build_insurance_benefits_table_html(designation) if has_ins else ""
    parts = []
    if pre_html or post_html:
        parts.append('<div class="bold" style="font-size: 9pt; margin-bottom: 4pt;">Notes:</div>')
    if pre_html:
        parts.append(f'<table class="notes-table" width="100%" cellpadding="0" cellspacing="0">{pre_html}</table>')
    if ins_html:
        parts.append(ins_html)
    if post_html:
        parts.append(f'<table class="notes-table" width="100%" cellpadding="0" cellspacing="0">{post_html}</table>')
    return "\n".join(parts)


def generate_salary_annexure_pdf(annexure, extra_data=None):
    """
    Generates a 3-page Salary Annexure PDF matching Final SA_General.docx & Final SA_US Taxation.docx:
    - General departments/teams -> 3 months probation
    - US Taxation / US Accounts -> 6 months probation
    Page 1: Annexure A (Employee Details / Probation / Notice) + ANNEXURE - B (Compensation & Benefits Statement*)
    Page 2: Notes (1-8) + 3-row Insurance Coverage Table + optional Joining Bonus / Extra Notes
    Page 3: Break up of Flexible Compensation + Table I (FBP Structure) + FBP Notes + Separation Note
    Returns: (filename, bytes_content, mimetype)
    """
    import html as html_lib
    from django.utils import timezone

    extra = extra_data if isinstance(extra_data, dict) else {}
    candidate = getattr(annexure, "job_application", None)
    effective_annex = _apply_offer_salary_overrides(annexure, extra)
    candidate_name_raw = getattr(candidate, "candidate_name", None) or "Candidate"

    job_obj = getattr(candidate, "job", None)
    mrf_obj = getattr(job_obj, "mrf", None) if job_obj else None
    onboarding_form = getattr(candidate, "onboarding_form", None) if candidate else None

    designation_raw = (
        str(extra.get("designation") or "").strip()
        or getattr(effective_annex, "designation", None)
        or (job_obj.designation.name if job_obj and getattr(job_obj, "designation", None) else None)
        or (onboarding_form.designation if onboarding_form and getattr(onboarding_form, "designation", None) else None)
        or "Employee"
    )
    department_raw = (
        str(extra.get("department") or "").strip()
        or (mrf_obj.department.name if mrf_obj and getattr(mrf_obj, "department", None) else "")
        or (job_obj.department.name if job_obj and getattr(job_obj, "department", None) else "")
        or (onboarding_form.department if onboarding_form and getattr(onboarding_form, "department", None) else "")
        or "General"
    )
    team_raw = (
        str(extra.get("team") or "").strip()
        or (getattr(mrf_obj, "team", None) or "")
        or (getattr(onboarding_form, "team", None) or "")
    )

    is_us = _is_us_offer_variant(department_raw, team_raw, designation_raw)
    if extra.get("probation_period"):
        probation_period = html_lib.escape(str(extra["probation_period"]).strip())
    else:
        probation_period, _ = resolve_probation_period(department_raw, team_raw)
    notice_prob_raw, notice_conf_raw = resolve_notice_periods(
        candidate=candidate,
        overrides=extra,
        onboarding_form=onboarding_form,
    )
    notice_probation = html_lib.escape(notice_prob_raw)
    notice_confirmation = html_lib.escape(notice_conf_raw)

    joining_raw = (
        extra.get("joining_date")
        or getattr(candidate, "joining_date", None)
        or getattr(onboarding_form, "joining_date", None)
    )
    joining_obj = _parse_date_value(joining_raw) if joining_raw else None
    if joining_obj:
        joining_date_str = joining_obj.strftime("%B %d, %Y")
    elif joining_raw:
        joining_date_str = str(joining_raw).strip()
    else:
        joining_date_str = timezone.now().date().strftime("%B %d, %Y")

    branch_override = extra.get("branch_address")
    if branch_override:
        reg_addr_raw = str(branch_override).strip()
    elif candidate is not None:
        try:
            from .zoho_sign import resolve_branch_location
            _, reg_addr_raw = resolve_branch_location(candidate, None)
        except Exception:
            reg_addr_raw = _DEFAULT_OFFICE_ADDRESS
    else:
        reg_addr_raw = _DEFAULT_OFFICE_ADDRESS
    reg_addr_raw = reg_addr_raw or _DEFAULT_OFFICE_ADDRESS

    candidate_name = html_lib.escape(str(candidate_name_raw))
    designation = html_lib.escape(str(designation_raw))
    department = html_lib.escape(str(department_raw))
    joining_date_esc = html_lib.escape(str(joining_date_str))
    reg_addr = html_lib.escape(str(reg_addr_raw))

    comp = compute_offer_compensation(effective_annex)
    joining_bonus = _extract_joining_bonus(candidate, effective_annex, extra_data=extra)

    resolved_notes = resolve_annexure_notes(
        annexure=annexure,
        variant="salary_annexure",
        extra_data=extra,
        joining_bonus=joining_bonus,
    )
    main_notes_html = _build_main_notes_block_html(resolved_notes, html_lib_mod=html_lib, designation=designation_raw)

    fbp_entries = list(resolved_notes["fbp_notes"])
    if resolved_notes.get("separation_note"):
        fbp_entries.append(resolved_notes["separation_note"])
    fbp_notes_html = _render_note_rows_html(
        fbp_entries,
        start_index=1,
        td_num_style='width:4%; padding:2pt 4pt 2pt 2pt; border:none; vertical-align:top;',
        td_body_style='width:96%; padding:2pt 0; border:none; vertical-align:top; text-align:justify;',
        html_lib_mod=html_lib,
    )

    annex_a_html = _build_sa_annex_a_table_html(
        candidate_name,
        designation,
        department,
        joining_date_esc,
        reg_addr,
        probation_period,
        notice_probation,
        notice_confirmation,
        table_class="annex-a-table",
    )
    comp_table_html = _build_sa_compensation_table_html(
        "ANNEXURE &ndash; B",
        candidate_name,
        designation,
        comp,
        table_class="annex-c-table",
    )
    fbp_table_html = _build_sa_fbp_table_html(comp, table_class="annex-c-table")

    letterhead_uri = _get_letterhead_data_uri()
    letterhead_img_html = (
        f'<img src="{letterhead_uri}" class="letterhead-bg" alt="">'
        if letterhead_uri
        else ""
    )

    def _build_html(bg_img_html):
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
    @page {{
        size: letter;
        margin: 0.88in 0.85in 1.10in 0.85in;
    }}
    body {{
        font-family: "Source Sans Pro", Calibri, Arial, sans-serif;
        font-size: 9pt;
        color: #000000;
        line-height: 1.2;
        margin: 0;
        padding: 0;
        background-color: transparent;
    }}
    .letterhead-bg {{
        position: fixed;
        top: -0.88in;
        left: -0.85in;
        width: 8.5in;
        height: 11in;
        z-index: -1;
    }}
    table.annex-a-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 8.2pt;
        margin-bottom: 6pt;
        table-layout: fixed;
    }}
    table.annex-a-table td {{
        border: 0.75pt solid #000000;
        padding: 2pt 6pt;
        vertical-align: middle;
        line-height: 1.12;
        word-wrap: break-word;
    }}
    table.annex-c-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 8.1pt;
        margin-bottom: 4pt;
        table-layout: fixed;
    }}
    table.annex-c-table td {{
        border: 0.75pt solid #000000;
        padding: 2pt 5pt;
        vertical-align: middle;
        line-height: 1.1;
        word-wrap: break-word;
    }}
    .navy-cell {{
        background-color: #153D64;
        color: #FFFFFF;
        font-weight: bold;
    }}
    .subhdr-cell {{
        background-color: #BFBFBF;
        color: #000000;
        font-weight: bold;
    }}
    .cat-grey-cell {{
        background-color: #C5C6C6;
        color: #000000;
        font-weight: bold;
        text-align: center;
        vertical-align: middle;
        font-size: 8pt;
        line-height: 1.12;
    }}
    .text-center {{ text-align: center; }}
    .bold {{ font-weight: bold; }}
    table.notes-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 8.8pt;
        line-height: 1.3;
        margin-bottom: 4pt;
    }}
    table.notes-table td {{ border: none; }}
    table.ins-table {{
        width: 90%;
        margin: 2pt 0 6pt 16pt;
        border-collapse: collapse;
        font-size: 8.7pt;
        line-height: 1.25;
    }}
    table.ins-table td {{
        border: none;
        padding: 1.5pt 4pt 1.5pt 0;
    }}
    .page-break {{ page-break-after: always; }}
</style>
</head>
<body>
{bg_img_html}

<!-- ════════════════════════ PAGE 1: ANNEXURE A + ANNEXURE B ════════════════════════ -->
{annex_a_html}
{comp_table_html}

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 2: NOTES + INSURANCE + TABLE I FBP ════════════════════════ -->
{main_notes_html or ''}

<div class="text-center bold" style="font-size: 9.5pt; margin-top: 6pt; margin-bottom: 4pt;">
    Break up of Flexible Compensation
</div>
<p style="font-size: 8.4pt; text-align: justify; margin: 0 0 5pt 0;">
    Along with your Basic Salary and Provident Fund (PF), the following components are available in a way best suited for availing tax benefits.
</p>
{fbp_table_html}

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 3: FBP NOTES ════════════════════════ -->
{f'<table class="notes-table" width="100%" cellpadding="0" cellspacing="0" style="font-size: 8.8pt; line-height: 1.3;">{fbp_notes_html}</table>' if fbp_notes_html else '&nbsp;'}

</body>
</html>"""

    pdf_bytes = _render_letterhead_html_pdf(
        _build_html(""),
        _build_html(letterhead_img_html),
        pagesize=letter,
    )
    safe = candidate_name_raw.replace(" ", "_").replace("/", "_")
    filename = f"Salary_Annexure_{safe}.pdf"
    return (filename, pdf_bytes, "application/pdf")


# ─────────────────────────────────────────────────────────────────────────────
# Offer Letter PDF (Matching Offer Letter - Archit Jindal.pdf - 5 Pages)
# ─────────────────────────────────────────────────────────────────────────────

def compute_offer_compensation(annexure):
    """
    Compute reconciled monthly and annual compensation components from a SalaryAnnexure
    instance (or None), guaranteeing mathematical consistency across all PDF templates.
    Uses the full calculate_salary_annexure_from_ctc + allocate_fbp_components logic
    for stale payloads and CTC-only cases. Returns the complete key set expected by
    generate_salary_annexure_pdf() and generate_offer_letter_pdf().
    """
    if annexure is None:
        return {
            "basic_m": 0, "basic_a": 0,
            "hra_m": 0, "hra_a": 0,
            "med_m": 0, "med_a": 0,
            "lta_m": 0, "lta_a": 0,
            "tel_m": 0, "tel_a": 0,
            "books_m": 0, "books_a": 0,
            "uniform_m": 0, "uniform_a": 0,
            "driver_m": 0, "driver_a": 0,
            "car_m": 0, "car_a": 0,
            "meal_m": 0, "meal_a": 0,
            "special_m": 0, "special_a": 0,
            "child_edu_m": 0, "child_edu_a": 0,
            "conveyance_m": 0, "conveyance_a": 0,
            "self_edu_m": 0, "self_edu_a": 0,
            "table1_self_edu_m": 0, "table1_self_edu_a": 0,
            "total_fbp_m": 0, "total_fbp_a": 0,
            "basket_m": 0, "basket_a": 0,
            "gross_m": 0, "gross_a": 0,
            "emp_pf_m": 0, "emp_pf_a": 0,
            "emp_ins_m": 0, "emp_ins_a": 0,
            "emp_var_m": 0, "emp_var_a": 0,
            "emp_grat_m": 0, "emp_grat_a": 0,
            "emp_esic_m": 0, "emp_esic_a": 0,
            "stat_b_m": 0, "stat_b_a": 0,
            "total_fixed_m": 0, "total_fixed_a": 0,
            "var_d_m": 0, "var_d_a": 0,
            "emp_total_m": 0, "emp_total_a": 0,
            "ctc_m": 0, "ctc_a": 0,
            "ee_pt_m": 0, "ee_pt_a": 0,
            "ee_pf_m": 0, "ee_pf_a": 0,
            "ee_esic_m": 0, "ee_esic_a": 0,
            "ee_total_m": 0, "ee_total_a": 0,
            "net_m": 0, "net_a": 0,
        }

    # Prefer full CTC-only calculation when we only have ctc_annual (V2 fast path)
    stored_ctc_a = float(getattr(annexure, "ctc_annual", 0) or 0)
    if stored_ctc_a > 0 and (
        float(getattr(annexure, "basic_da", 0) or 0) == 0
        and float(getattr(annexure, "gross_monthly", 0) or 0) == 0
    ):
        calc = calculate_salary_annexure_from_ctc(
            ctc_annual=stored_ctc_a,
            grade="auto",
            designation=getattr(annexure, "designation", None),
            insurance=getattr(annexure, "employer_insurance", None),
            include_pf=getattr(annexure, "include_pf", True),
            include_pt=getattr(annexure, "include_pt", True),
            pf_mode=getattr(annexure, "pf_mode", None),
        )
        # convert the full dict from calculate_... to the expected float keys
        return {
            "basic_m": float(calc["basic_da"]), "basic_a": float(calc["basic_da"]) * 12,
            "hra_m": float(calc.get("hra", 0)), "hra_a": float(calc.get("hra", 0)) * 12,
            "med_m": 0, "med_a": 0,
            "lta_m": float(calc.get("leave_travel_allowance", 0)), "lta_a": float(calc.get("leave_travel_allowance", 0)) * 12,
            "tel_m": float(calc.get("telephone_internet_allowance", 0)), "tel_a": float(calc.get("telephone_internet_allowance", 0)) * 12,
            "books_m": float(calc.get("books_periodicals", 0)), "books_a": float(calc.get("books_periodicals", 0)) * 12,
            "uniform_m": 0, "uniform_a": 0,
            "driver_m": 0, "driver_a": 0,
            "car_m": 0, "car_a": 0,
            "meal_m": float(calc.get("meals_allowance", 0)), "meal_a": float(calc.get("meals_allowance", 0)) * 12,
            "special_m": float(calc.get("special_allowance", 0)), "special_a": float(calc.get("special_allowance", 0)) * 12,
            "child_edu_m": float(calc.get("children_education_allowance", 0)), "child_edu_a": float(calc.get("children_education_allowance", 0)) * 12,
            "conveyance_m": float(calc.get("conveyance_allowance", 0)), "conveyance_a": float(calc.get("conveyance_allowance", 0)) * 12,
            "self_edu_m": 0, "self_edu_a": 0,
            "table1_self_edu_m": float(calc.get("special_allowance", 0)), "table1_self_edu_a": float(calc.get("special_allowance", 0)) * 12,
            "total_fbp_m": float(calc["basket_allowances"]), "total_fbp_a": float(calc["basket_allowances"]) * 12,
            "basket_m": float(calc["basket_allowances"]), "basket_a": float(calc["basket_allowances"]) * 12,
            "gross_m": float(calc["gross_monthly"]), "gross_a": float(calc["gross_monthly"]) * 12,
            "emp_pf_m": float(calc["employer_pf"]), "emp_pf_a": float(calc["employer_pf"]) * 12,
            "emp_ins_m": float(calc["employer_insurance"]), "emp_ins_a": float(calc["employer_insurance"]) * 12,
            "emp_var_m": float(calc["employer_variable_component"]), "emp_var_a": float(calc["employer_variable_component"]) * 12,
            "emp_grat_m": float(calc["employer_gratuity"]), "emp_grat_a": float(calc["employer_gratuity"]) * 12,
            "emp_esic_m": float(calc["employer_esic"]), "emp_esic_a": float(calc["employer_esic"]) * 12,
            "stat_b_m": float(calc["employer_pf"]) + float(calc["employer_esic"]), "stat_b_a": (float(calc["employer_pf"]) + float(calc["employer_esic"])) * 12,
            "total_fixed_m": float(calc["gross_monthly"]) + float(calc["employer_pf"]) + float(calc["employer_esic"]),
            "total_fixed_a": (float(calc["gross_monthly"]) + float(calc["employer_pf"]) + float(calc["employer_esic"])) * 12,
            "var_d_m": float(calc["employer_insurance"]) + float(calc["employer_variable_component"]) + float(calc["employer_gratuity"]),
            "var_d_a": (float(calc["employer_insurance"]) + float(calc["employer_variable_component"]) + float(calc["employer_gratuity"])) * 12,
            "emp_total_m": float(calc.get("employer_total", 0)), "emp_total_a": float(calc.get("employer_total", 0)) * 12,
            "ctc_m": float(calc["ctc_monthly"]), "ctc_a": float(calc["ctc_annual"]),
            "ee_pt_m": float(calc["employee_pt"]), "ee_pt_a": float(calc["employee_pt"]) * 12,
            "ee_pf_m": float(calc["employee_pf"]), "ee_pf_a": float(calc["employee_pf"]) * 12,
            "ee_esic_m": float(calc["employee_esic"]), "ee_esic_a": float(calc["employee_esic"]) * 12,
            "ee_total_m": float(calc["employee_total"]), "ee_total_a": float(calc["employee_total"]) * 12,
            "net_m": float(calc["net_monthly"]), "net_a": float(calc["net_monthly"]) * 12,
        }

    # Legacy path - use values from DB + auto-fill missing FBP
    basic_m = float(getattr(annexure, "basic_da", 0) or 0)
    hra_m = float(getattr(annexure, "hra", 0) or 0)
    med_m = float(getattr(annexure, "medical_allowance", 0) or 0)
    lta_m = float(getattr(annexure, "leave_travel_allowance", 0) or 0)
    tel_m = float(getattr(annexure, "telephone_internet_allowance", 0) or 0)
    books_m = float(getattr(annexure, "books_periodicals", 0) or 0)
    uniform_m = float(getattr(annexure, "uniform_allowance", 0) or 0)
    driver_m = float(getattr(annexure, "driver_salary", 0) or 0)
    car_m = float(getattr(annexure, "car_maintenance", 0) or 0)
    meal_m = float(getattr(annexure, "meals_allowance", 0) or 0)
    special_m = float(getattr(annexure, "special_allowance", 0) or 0)
    child_edu_m = float(getattr(annexure, "children_education_allowance", 0) or 0)
    conveyance_m = float(getattr(annexure, "conveyance_allowance", 0) or 0)

    stored_basket_m = float(getattr(annexure, "basket_allowances", 0) or 0)
    stored_gross_m = float(getattr(annexure, "gross_monthly", 0) or 0)
    stored_ctc_a = float(getattr(annexure, "ctc_annual", 0) or 0)

    emp_pf_m = float(getattr(annexure, "employer_pf", 0) or 0)
    emp_ins_m = float(getattr(annexure, "employer_insurance", 0) or 0)
    emp_var_m = float(getattr(annexure, "employer_variable_component", 0) or 0)
    emp_grat_m = float(getattr(annexure, "employer_gratuity", 0) or 0)
    emp_esic_m = float(getattr(annexure, "employer_esic", 0) or 0)

    ee_pt_m = float(getattr(annexure, "employee_pt", 0) or 0)
    ee_pf_m = float(getattr(annexure, "employee_pf", 0) or 0)
    ee_esic_m = float(getattr(annexure, "employee_esic", 0) or 0)

    table1_core = (
        hra_m + child_edu_m + tel_m + lta_m
        + meal_m + conveyance_m + books_m + special_m
    )

    extra_allow = med_m + uniform_m + driver_m + car_m
    component_sum = table1_core + extra_allow

    should_recalculate_table1 = (
        stored_ctc_a > 0
        and basic_m > 0
        and books_m == 0
        and extra_allow == 0
        and (
            stored_basket_m > 0
            or stored_gross_m > basic_m
        )
    )

    if should_recalculate_table1:

        # Exact grade selection from Structure.xlsx I2.
        allocation_grade = resolve_grade_from_ctc(
            stored_ctc_a
        )

        # Preserve the existing total FBP.
        target_fbp = (
            stored_basket_m
            if stored_basket_m > 0
            else stored_gross_m - basic_m
        )

        # Recalculate D28:D35 using grade-specific lookups.
        alloc = allocate_fbp_components(
            basic_m,
            target_fbp,
            grade=allocation_grade,
        )

        hra_m = float(alloc["hra"])

        child_edu_m = float(
            alloc["children_education_allowance"]
        )

        tel_m = float(
            alloc["telephone_internet_allowance"]
        )

        lta_m = float(
            alloc["leave_travel_allowance"]
        )

        meal_m = float(
            alloc["meals_allowance"]
        )

        conveyance_m = float(
            alloc["conveyance_allowance"]
        )

        special_m = float(
            alloc["special_allowance"]
        )

        table1_core = (
            hra_m
            + child_edu_m
            + tel_m
            + lta_m
            + meal_m
            + conveyance_m
            + books_m
            + special_m
        )

        component_sum = table1_core + extra_allow

    # Preserve legacy auto-allocation for records without
    # an existing Table I breakdown.
    elif component_sum == 0 and (
        stored_basket_m > 0
        or stored_gross_m > basic_m
    ):

        if stored_ctc_a > 0:
            allocation_grade = resolve_grade_from_ctc(
                stored_ctc_a
            )
        else:
            allocation_grade = str(
                getattr(annexure, "grade", None) or "D"
            ).strip().upper()

            if allocation_grade.startswith("GRADE "):
                allocation_grade = allocation_grade[6:].strip()

            if allocation_grade not in GRADE_FBP_CAPS:
                allocation_grade = "D"

        target_fbp = (
            stored_basket_m
            if stored_basket_m > 0
            else max(0.0, stored_gross_m - basic_m)
        )

        alloc = allocate_fbp_components(
            basic_m,
            target_fbp,
            grade=allocation_grade,
        )

        hra_m = float(alloc["hra"])
        child_edu_m = float(alloc["children_education_allowance"])
        tel_m = float(alloc["telephone_internet_allowance"])
        lta_m = float(alloc["leave_travel_allowance"])
        meal_m = float(alloc["meals_allowance"])
        conveyance_m = float(alloc["conveyance_allowance"])
        special_m = float(alloc["special_allowance"])
        table1_core = (
            hra_m
            + child_edu_m
            + tel_m
            + lta_m
            + meal_m
            + conveyance_m
            + books_m
            + special_m
        )

        component_sum = table1_core + extra_allow

    basket_m = component_sum if component_sum > 0 else stored_basket_m
    gross_m = basic_m + basket_m

    stat_b_m = emp_pf_m + emp_esic_m
    total_fixed_m = gross_m + stat_b_m
    var_d_m = emp_ins_m + emp_var_m + emp_grat_m
    emp_total_m = stat_b_m + var_d_m
    ctc_m = total_fixed_m + var_d_m
    ctc_a = (
        stored_ctc_a
        if (stored_ctc_a > 0 and abs(stored_ctc_a - ctc_m * 12) <= 12)
        else ctc_m * 12
    )

    ee_total_m = ee_pt_m + ee_pf_m + ee_esic_m
    net_m = gross_m - ee_total_m

    self_edu_m = books_m + special_m
    table1_self_edu_m = self_edu_m + extra_allow
    total_fbp_m = hra_m + child_edu_m + tel_m + lta_m + meal_m + conveyance_m + table1_self_edu_m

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
        "self_edu_m": self_edu_m, "self_edu_a": self_edu_m * 12,
        "table1_self_edu_m": table1_self_edu_m, "table1_self_edu_a": table1_self_edu_m * 12,
        "total_fbp_m": total_fbp_m, "total_fbp_a": total_fbp_m * 12,
        "basket_m": basket_m, "basket_a": basket_m * 12,
        "gross_m": gross_m, "gross_a": gross_m * 12,
        "emp_pf_m": emp_pf_m, "emp_pf_a": emp_pf_m * 12,
        "emp_ins_m": emp_ins_m, "emp_ins_a": emp_ins_m * 12,
        "emp_var_m": emp_var_m, "emp_var_a": emp_var_m * 12,
        "emp_grat_m": emp_grat_m, "emp_grat_a": emp_grat_m * 12,
        "emp_esic_m": emp_esic_m, "emp_esic_a": emp_esic_m * 12,
        "stat_b_m": stat_b_m, "stat_b_a": stat_b_m * 12,
        "total_fixed_m": total_fixed_m, "total_fixed_a": total_fixed_m * 12,
        "var_d_m": var_d_m, "var_d_a": var_d_m * 12,
        "emp_total_m": emp_total_m, "emp_total_a": emp_total_m * 12,
        "ctc_m": ctc_m, "ctc_a": ctc_a,
        "ee_pt_m": ee_pt_m, "ee_pt_a": ee_pt_m * 12,
        "ee_pf_m": ee_pf_m, "ee_pf_a": ee_pf_m * 12,
        "ee_esic_m": ee_esic_m, "ee_esic_a": ee_esic_m * 12,
        "ee_total_m": ee_total_m, "ee_total_a": ee_total_m * 12,
        "net_m": net_m, "net_a": net_m * 12,
    }


def _is_us_offer_variant(department_raw="", team_raw="", designation_raw=""):
    """Return True when candidate belongs to US Accounts / US Taxation variant."""
    combined = f"{department_raw} {team_raw} {designation_raw}".lower()
    return any(
        tok in combined
        for tok in ("taxation", "tax", "us accounts", "us_accounts", "us account")
    )


def _resolve_offer_salutation(candidate, candidate_name_raw):
    """Derive salutation (Mr. / Ms. / Mr./Ms.) unless name already carries an honorific."""
    trimmed = (candidate_name_raw or "").strip().lower()
    if trimmed.startswith(("mr.", "mr ", "ms.", "ms ", "mrs.", "mrs ", "dr.", "dr ")):
        return ""

    explicit_sal = getattr(candidate, "salutation", None)
    if explicit_sal and str(explicit_sal).strip():
        return str(explicit_sal).strip()

    gender = getattr(candidate, "gender", None)
    if not gender:
        try:
            onboarding_form = getattr(candidate, "onboarding_form", None)
            gender = getattr(onboarding_form, "gender", None)
        except Exception:
            gender = None
    if not gender:
        try:
            bgv_qs = getattr(candidate, "bgv_records", None)
            latest_bgv = bgv_qs.order_by("-created_at").first() if bgv_qs is not None else None
            gender = getattr(latest_bgv, "gender", None)
        except Exception:
            gender = None

    g = str(gender or "").strip().lower()
    if g in ("male", "m"):
        return "Mr."
    if g in ("female", "f"):
        return "Ms."
    return "Mr./Ms."


def _extract_approval_note_notice_periods(candidate):
    """
    Read notice_period_probation / notice_period_confirmation from the candidate's
    latest approved ApprovalNote payload (falling back to the latest ApprovalNote).
    Returns (probation_str, confirmation_str), each possibly empty string.
    """
    if candidate is None:
        return "", ""
    notes = []
    # Support SimpleNamespace/mocked candidates without a DB pk safely
    if hasattr(candidate, "approval_notes") and hasattr(candidate.approval_notes, "order_by"):
        try:
            notes = list(candidate.approval_notes.order_by("-created_at")[:5])
        except Exception:
            notes = []
    elif getattr(candidate, "pk", None) is not None:
        try:
            from onboarding.models import ApprovalNote
            notes = list(
                ApprovalNote.objects.filter(candidate=candidate).order_by("-created_at")[:5]
            )
        except Exception:
            notes = []

    if not notes:
        return "", ""

    # Prefer approved note if any; otherwise latest note
    ordered = [n for n in notes if getattr(n, "status", None) == "approved"] + [
        n for n in notes if getattr(n, "status", None) != "approved"
    ]
    prob = ""
    conf = ""
    for note in ordered:
        payload = getattr(note, "payload", None) or {}
        if not isinstance(payload, dict):
            continue
        if not prob:
            raw_p = payload.get("notice_period_probation")
            if raw_p is not None and str(raw_p).strip():
                prob = str(raw_p).strip()
        if not conf:
            raw_c = payload.get("notice_period_confirmation")
            if raw_c is not None and str(raw_c).strip():
                conf = str(raw_c).strip()
        if prob and conf:
            break
    return prob, conf


def resolve_notice_periods(candidate=None, overrides=None, onboarding_form=None, default_probation="1 Month", default_confirmation="2 Months"):
    """
    Resolve (notice_period_probation, notice_period_confirmation) with clear precedence:
    1. Explicit overrides / extra_data
    2. OnboardingForm fields (when present and non-empty)
    3. ApprovalNote payload (prefers approved note, else latest)
    4. Defaults ('1 Month', '2 Months')
    """
    ov = overrides if isinstance(overrides, dict) else {}
    if onboarding_form is None and candidate is not None:
        try:
            onboarding_form = getattr(candidate, "onboarding_form", None)
        except Exception:
            onboarding_form = None

    def _clean(val):
        s = str(val).strip() if val is not None else ""
        return s

    prob = _clean(ov.get("notice_period_probation")) or (
        _clean(getattr(onboarding_form, "notice_period_probation", None)) if onboarding_form else ""
    )
    conf = _clean(ov.get("notice_period_confirmation")) or (
        _clean(getattr(onboarding_form, "notice_period_confirmation", None)) if onboarding_form else ""
    )

    if not prob or not conf:
        an_prob, an_conf = _extract_approval_note_notice_periods(candidate)
        if not prob:
            prob = an_prob
        if not conf:
            conf = an_conf

    return prob or default_probation, conf or default_confirmation


def _extract_joining_bonus(candidate, annexure, extra_data=None):
    """Extract optional positive joining bonus amount from extra_data, annexure, or candidate."""
    raw_candidates = []
    if isinstance(extra_data, dict):
        raw_candidates.append(extra_data.get("joining_bonus"))
    for obj in (annexure, candidate):
        if obj is None:
            continue
        raw_candidates.append(getattr(obj, "joining_bonus", None))
        obj_extra = getattr(obj, "extra_data", None)
        if isinstance(obj_extra, dict):
            raw_candidates.append(obj_extra.get("joining_bonus"))
    for val in raw_candidates:
        if val is None or val == "":
            continue
        try:
            num = float(str(val).replace(",", "").strip())
            if num > 0:
                return num
        except (ValueError, TypeError):
            continue
    return 0


_OFFER_SALARY_COMPONENT_KEYS = (
    "basic_da",
    "basket_allowances",
    "hra",
    "medical_allowance",
    "leave_travel_allowance",
    "telephone_internet_allowance",
    "books_periodicals",
    "uniform_allowance",
    "driver_salary",
    "car_maintenance",
    "meals_allowance",
    "special_allowance",
    "children_education_allowance",
    "conveyance_allowance",
    "gross_monthly",
    "employer_pf",
    "employer_esic",
    "employer_insurance",
    "employer_variable_component",
    "employer_gratuity",
    "employer_total",
    "employee_pf",
    "employee_pt",
    "employee_esic",
    "employee_total",
    "net_monthly",
    "ctc_annual",
)


def _apply_offer_salary_overrides(annexure, extra_data=None):
    """
    Build an in-memory annexure proxy when Offer Letter draft/override payload modifies
    compensation fields or CTC, preserving `annexure` DB records untouched.
    """
    from types import SimpleNamespace

    if not isinstance(extra_data, dict):
        return annexure

    raw_breakdown = extra_data.get("salary_breakdown")
    overrides = dict(raw_breakdown) if isinstance(raw_breakdown, dict) else {}
    for key in _OFFER_SALARY_COMPONENT_KEYS:
        if key in extra_data and extra_data[key] is not None:
            overrides[key] = extra_data[key]

    if not overrides:
        return annexure

    # If only CTC/offered_ctc changed without component fields, compute full breakup cleanly
    offered_ctc = overrides.get("ctc_annual") or extra_data.get("offered_ctc")
    has_component_override = any(
        k in overrides and k != "ctc_annual"
        for k in _OFFER_SALARY_COMPONENT_KEYS
    )
    if offered_ctc and not has_component_override:
        calc = calculate_salary_annexure_from_ctc(
            offered_ctc,
            grade=extra_data.get("grade") or getattr(annexure, "grade", None) or "auto",
            designation=extra_data.get("designation") or getattr(annexure, "designation", None),
            department=extra_data.get("department") or getattr(annexure, "department", None),
            pf_mode=extra_data.get("pf_mode") or getattr(annexure, "pf_mode", None),
        )
        overrides.update(calc)

    proxy_attrs = {}
    for attr in (
        "designation",
        "department",
        "grade",
        "pf_mode",
        "effective_from",
        "notes",
        "custom_annexure_notes",
        "joining_bonus",
        "extra_data",
        *_OFFER_SALARY_COMPONENT_KEYS,
    ):
        if annexure is not None and hasattr(annexure, attr):
            proxy_attrs[attr] = getattr(annexure, attr)
        elif attr not in proxy_attrs:
            proxy_attrs[attr] = 0 if attr in _OFFER_SALARY_COMPONENT_KEYS else None

    for key, val in overrides.items():
        if val is not None:
            proxy_attrs[key] = val
    proxy_attrs["components"] = SimpleNamespace(all=lambda: [])
    if "notes" in extra_data:
        proxy_attrs["notes"] = extra_data["notes"]
    if "custom_annexure_notes" in extra_data:
        proxy_attrs["custom_annexure_notes"] = extra_data["custom_annexure_notes"]
    return SimpleNamespace(**proxy_attrs)


def _format_offer_date_str(val, fallback_date=None):
    from datetime import datetime

    dt = val or fallback_date
    if isinstance(dt, str):
        raw = dt.strip()
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%B %d, %Y"):
            try:
                dt = datetime.strptime(raw, fmt).date()
                break
            except Exception:
                continue
    return dt.strftime("%B %d, %Y") if hasattr(dt, "strftime") else str(dt or "")


def build_default_offer_fields(
    candidate,
    annexure=None,
    reconfirmed_joining_date=None,
    branch_address=None,
):
    """
    Build the complete editable Offer Letter dictionary covering all template fields
    (candidate details, role/department, branch address, probation, notice, working hours,
    joining bonus, salary breakdown, and customizable annexure notes).
    """
    from django.utils import timezone
    from .zoho_sign import resolve_branch_location

    if annexure is None:
        try:
            annexure = getattr(candidate, "salary_annexure", None)
        except Exception:
            annexure = None

    candidate_name = str(getattr(candidate, "candidate_name", None) or "Candidate").strip() or "Candidate"
    salutation = _resolve_offer_salutation(candidate, candidate_name)
    designation = (getattr(annexure, "designation", None) if annexure else None) or ""
    if not designation:
        try:
            designation = candidate.job.designation.name
        except Exception:
            designation = "Associate"
    designation = str(designation or "Associate").strip()

    department = (getattr(annexure, "department", None) if annexure else None) or ""
    if not department:
        try:
            department = candidate.job.department.name or ""
        except Exception:
            pass
    if not department:
        try:
            department = candidate.job.mrf.department.name or ""
        except Exception:
            pass
    team_raw = getattr(candidate, "team", "") or ""
    dept_display = str(department or team_raw or "").strip()

    location_raw, resolved_branch_addr = resolve_branch_location(candidate, branch_address)
    onboarding_form = None
    try:
        onboarding_form = getattr(candidate, "onboarding_form", None)
    except Exception:
        onboarding_form = None

    addr_val = ""
    if onboarding_form and getattr(onboarding_form, "current_address", None):
        addr_val = onboarding_form.current_address.strip()
    if not addr_val:
        addr_val = str(
            getattr(candidate, "address", None) or getattr(candidate, "location", None) or "India"
        ).strip() or "India"

    today = timezone.now().date()
    joining_date_obj = reconfirmed_joining_date or getattr(candidate, "joining_date", None) or today
    profile = resolve_department_annexure_profile(department=dept_display, team=team_raw, designation=designation)

    notice_prob, notice_conf = resolve_notice_periods(
        candidate=candidate,
        onboarding_form=onboarding_form,
        default_probation=profile["notice_period_probation"],
        default_confirmation=profile["notice_period_confirmation"],
    )

    comp = compute_offer_compensation(annexure)
    joining_bonus = _extract_joining_bonus(candidate, annexure)
    resolved_notes = resolve_annexure_notes(annexure=annexure, variant="offer", joining_bonus=joining_bonus)

    return {
        "candidate_name": candidate_name,
        "salutation": salutation,
        "candidate_email": (getattr(candidate, "candidate_email", None) or "").strip(),
        "candidate_address": addr_val,
        "offer_date": today.isoformat(),
        "joining_date": joining_date_obj.isoformat() if hasattr(joining_date_obj, "isoformat") else str(joining_date_obj),
        "designation": designation,
        "department": dept_display,
        "branch_location": str(location_raw),
        "branch_address": str(resolved_branch_addr),
        "variant": profile["variant"],
        "probation_period": profile["probation_period"],
        "probation_words": profile["probation_words"],
        "notice_period_probation": str(notice_prob).strip(),
        "notice_period_confirmation": str(notice_conf).strip(),
        "reporting_time": profile["reporting_time"],
        "working_hours_text": profile["working_hours_text"],
        "joining_bonus": joining_bonus,
        "notes": (getattr(annexure, "notes", None) or "") if annexure else "",
        "custom_annexure_notes": (
            getattr(annexure, "custom_annexure_notes", None)
            if annexure and getattr(annexure, "custom_annexure_notes", None) is not None
            else {"main_notes": resolved_notes["main_notes"], "fbp_notes": resolved_notes["fbp_notes"]}
        ),
        "salary_breakdown": {
            "basic_da": int(round(comp["basic_m"])),
            "basket_allowances": int(round(comp["basket_m"])),
            "hra": int(round(comp["hra_m"])),
            "children_education_allowance": int(round(comp["child_edu_m"])),
            "telephone_internet_allowance": int(round(comp["tel_m"])),
            "leave_travel_allowance": int(round(comp["lta_m"])),
            "meals_allowance": int(round(comp["meal_m"])),
            "conveyance_allowance": int(round(comp["conveyance_m"])),
            "books_periodicals": int(round(comp["books_m"])),
            "special_allowance": int(round(comp["special_m"])),
            "gross_monthly": int(round(comp["gross_m"])),
            "employer_pf": int(round(comp["emp_pf_m"])),
            "employer_esic": int(round(comp["emp_esic_m"])),
            "employer_insurance": int(round(comp["emp_ins_m"])),
            "employer_variable_component": int(round(comp["emp_var_m"])),
            "employer_gratuity": int(round(comp["emp_grat_m"])),
            "employer_total": int(round(comp["emp_total_m"])),
            "employee_pf": int(round(comp["ee_pf_m"])),
            "employee_pt": int(round(comp["ee_pt_m"])),
            "employee_esic": int(round(comp["ee_esic_m"])),
            "employee_total": int(round(comp["ee_total_m"])),
            "net_monthly": int(round(comp["net_m"])),
            "ctc_annual": int(round(comp["ctc_a"])),
        },
    }


def generate_offer_letter_pdf(
    candidate,
    annexure=None,
    reconfirmed_joining_date=None,
    branch_address=None,
    for_esign=False,
    extra_data=None,
):
    """
    Generates the multi-page Offer Letter PDF matching Final Offer Letter_General.docx
    and Final Offer Letter_US Accounts.docx:
      - Pages 1-2: Offer Letter body + HR & Candidate signatures (Page 2 holds signatures)
      - Page 3: Annexure A (JOINING FORMALITIES + Documents Required table)
      - Page 4: Annexure B (Candidate / Joining / Registered Office / Probation / Notice table)
      - Page 5: ANNEXURE - C (Compensation & Benefits Statement* + Notes 1-8 + Insurance table + optional Joining Bonus)
      - Page 6: Break up of Flexible Compensation (Table I FBP Structure + Notes 1-7)
    Accepts full editable field overrides in `extra_data` (or linked draft `offer_fields`).
    Returns: (filename, bytes_content, mimetype)
    """
    import html as html_lib
    from .zoho_sign import resolve_branch_location

    if annexure is None:
        try:
            annexure = getattr(candidate, "salary_annexure", None)
        except Exception:
            annexure = None

    overrides = extra_data if isinstance(extra_data, dict) else {}
    effective_annexure = _apply_offer_salary_overrides(annexure, overrides)

    candidate_name_raw = str(
        overrides.get("candidate_name") or getattr(candidate, "candidate_name", None) or "Candidate"
    ).strip() or "Candidate"
    candidate_name = html_lib.escape(candidate_name_raw)

    if "salutation" in overrides and overrides.get("salutation") is not None:
        salutation = str(overrides.get("salutation")).strip()
    else:
        salutation = _resolve_offer_salutation(candidate, candidate_name_raw)
    addressed_name = f"{html_lib.escape(salutation)} {candidate_name}".strip() if salutation else candidate_name

    designation_raw = (
        overrides.get("designation")
        or (getattr(effective_annexure, "designation", None) if effective_annexure else None)
    )
    if not designation_raw:
        try:
            designation_raw = candidate.job.designation.name
        except Exception:
            designation_raw = "Associate"
    designation_raw = str(designation_raw or "Associate").strip()
    designation = html_lib.escape(designation_raw)

    department_raw = overrides.get("department")
    if department_raw is None:
        department_raw = (getattr(effective_annexure, "department", None) if effective_annexure else None) or ""
    if not department_raw:
        try:
            department_raw = candidate.job.department.name or ""
        except Exception:
            pass
    if not department_raw:
        try:
            department_raw = candidate.job.mrf.department.name or ""
        except Exception:
            pass
    team_raw = ""
    try:
        team_raw = getattr(candidate, "team", "") or ""
    except Exception:
        pass
    dept_display_raw = str(department_raw or team_raw or "").strip()
    department = html_lib.escape(dept_display_raw)
    position_with_dept = f"{designation}, {department}" if department else designation

    effective_branch_arg = branch_address or overrides.get("branch_address") or overrides.get("registered_office_address")
    location_raw, resolved_branch_address_raw = resolve_branch_location(candidate, effective_branch_arg)
    if overrides.get("branch_location"):
        location_raw = str(overrides["branch_location"]).strip()
    if overrides.get("registered_office_address"):
        resolved_branch_address_raw = str(overrides["registered_office_address"]).strip()
    elif overrides.get("branch_address") and not branch_address:
        resolved_branch_address_raw = str(overrides["branch_address"]).strip()
    location = html_lib.escape(str(location_raw))
    resolved_branch_address = html_lib.escape(str(resolved_branch_address_raw))

    onboarding_form = None
    try:
        onboarding_form = getattr(candidate, "onboarding_form", None)
    except Exception:
        onboarding_form = None

    override_addr = overrides.get("candidate_address") if "candidate_address" in overrides else overrides.get("address")
    address_lines = []
    if override_addr is not None and str(override_addr).strip():
        address_lines = [line.strip() for line in str(override_addr).splitlines() if line.strip()]
    elif onboarding_form and getattr(onboarding_form, "current_address", None):
        address_lines = [line.strip() for line in onboarding_form.current_address.splitlines() if line.strip()]
    if not address_lines:
        loc = getattr(candidate, "address", None) or getattr(candidate, "location", None)
        if loc:
            address_lines = [line.strip() for line in str(loc).splitlines() if line.strip()]
        else:
            address_lines = ["India"]
    address_html = "<br>".join(html_lib.escape(line) for line in address_lines)

    from django.utils import timezone
    today = timezone.now().date()
    today_formatted = _format_offer_date_str(overrides.get("offer_date"), fallback_date=today)

    joining_date_raw = reconfirmed_joining_date or overrides.get("joining_date") or getattr(candidate, "joining_date", None) or today
    joining_date_str = _format_offer_date_str(joining_date_raw, fallback_date=today)
    joining_date_esc = html_lib.escape(joining_date_str)

    notice_probation_raw, notice_confirmation_raw = resolve_notice_periods(
        candidate=candidate,
        overrides=overrides,
        onboarding_form=onboarding_form,
    )
    notice_probation = html_lib.escape(notice_probation_raw)
    notice_confirmation = html_lib.escape(notice_confirmation_raw)

    reporting_time_raw = str(overrides.get("reporting_time") or "10:30 AM").strip() or "10:30 AM"
    reporting_time_esc = html_lib.escape(reporting_time_raw)

    explicit_variant = str(overrides.get("variant") or "").strip().lower()
    if explicit_variant in ("us_accounts", "us_taxation", "us"):
        is_us = True
    elif explicit_variant in ("general", "standard"):
        is_us = False
    else:
        is_us = _is_us_offer_variant(department_raw, team_raw, designation_raw)

    if overrides.get("probation_period"):
        probation_period = html_lib.escape(str(overrides["probation_period"]).strip())
    else:
        probation_period, _ = resolve_probation_period(department_raw, team_raw)

    if overrides.get("probation_words"):
        probation_words = html_lib.escape(str(overrides["probation_words"]).strip())
    elif overrides.get("probation_period") and "6" in str(overrides["probation_period"]):
        probation_words = "6 (six) months"
    elif overrides.get("probation_period") and "3" in str(overrides["probation_period"]):
        probation_words = "3 (three) months"
    else:
        probation_words = "6 (six) months" if is_us else "3 (three) months"

    custom_working_hours = str(overrides.get("working_hours_text") or "").strip()
    if custom_working_hours:
        paragraphs = [p.strip() for p in custom_working_hours.splitlines() if p.strip()]
        working_hours_html = "\n".join(
            f'<p class="offer-p">\n    {html_lib.escape(p)}\n</p>' for p in paragraphs
        )
    elif is_us:
        working_hours_html = """<p class="offer-p">
    Your working hours, shift timings and work arrangement [such as Work from Home (WFH), Work from Office (WFO) or Hybrid] shall be determined by the Company from time to time based on business and operational requirements. The Company reserves the right to revise your shift schedule including shifts extending up to 1:00 AM (IST), by providing at least 10 days prior notice. Your total scheduled working hours shall remain 9.5 hours per day, subject to applicable laws and Company policies. You may also be required to report to the office as directed by the Company.
</p>"""
    else:
        working_hours_html = """<p class="offer-p">
    Your working hours shall be as per the Company&rsquo;s policy and may be amended at the Company&rsquo;s sole discretion, subject to applicable laws, with prior notice. You may be required to work additional hours on certain days, subject to applicable laws, with prior notice from the Company. Your shift timings will be communicated to you and specified in your employment agreement at the time of joining. The Company reserves the right to reschedule your shift timings at its sole discretion, upon prior notice.
</p>
<p class="offer-p">
    You may be required to report to the Company&rsquo;s office from time to time, as per the operational requirements of the Company.
</p>"""

    comp = compute_offer_compensation(effective_annexure)
    basic_m, basic_a = comp["basic_m"], comp["basic_a"]
    hra_m, hra_a = comp["hra_m"], comp["hra_a"]
    lta_m, lta_a = comp["lta_m"], comp["lta_a"]
    tel_m, tel_a = comp["tel_m"], comp["tel_a"]
    meal_m, meal_a = comp["meal_m"], comp["meal_a"]
    child_edu_m, child_edu_a = comp["child_edu_m"], comp["child_edu_a"]
    conveyance_m, conveyance_a = comp["conveyance_m"], comp["conveyance_a"]
    table1_self_edu_m = comp.get("table1_self_edu_m", comp["special_m"] + comp["books_m"])
    table1_self_edu_a = comp.get("table1_self_edu_a", table1_self_edu_m * 12)
    total_fbp_m = comp.get("total_fbp_m", comp["basket_m"])
    total_fbp_a = comp.get("total_fbp_a", comp["basket_a"])
    gross_m, gross_a = comp["gross_m"], comp["gross_a"]
    emp_pf_m, emp_pf_a = comp["emp_pf_m"], comp["emp_pf_a"]
    emp_esic_m, emp_esic_a = comp["emp_esic_m"], comp["emp_esic_a"]
    stat_b_m = comp.get("stat_b_m", emp_pf_m + emp_esic_m)
    stat_b_a = comp.get("stat_b_a", emp_pf_a + emp_esic_a)
    total_fixed_m = comp.get("total_fixed_m", gross_m + stat_b_m)
    total_fixed_a = comp.get("total_fixed_a", gross_a + stat_b_a)
    emp_ins_m, emp_ins_a = comp["emp_ins_m"], comp["emp_ins_a"]
    emp_var_m, emp_var_a = comp["emp_var_m"], comp["emp_var_a"]
    emp_grat_m, emp_grat_a = comp["emp_grat_m"], comp["emp_grat_a"]
    var_d_m = comp.get("var_d_m", emp_ins_m + emp_var_m + emp_grat_m)
    var_d_a = comp.get("var_d_a", emp_ins_a + emp_var_a + emp_grat_a)
    ctc_m, ctc_a = comp["ctc_m"], comp["ctc_a"]

    joining_bonus = _extract_joining_bonus(candidate, effective_annexure, extra_data=overrides)

    letterhead_uri = _get_letterhead_data_uri()
    letterhead_img_html = (
        f'<img src="{letterhead_uri}" class="letterhead-bg" alt="">'
        if letterhead_uri
        else ""
    )

    date_line = "Date:" if for_esign else f"Date: {today_formatted}"

    def _offer_note_row(idx, body_html):
        return (
            f'<tr><td width="16" valign="top" style="width: 16pt; vertical-align: top; padding: 1pt 3pt 1pt 0;">{idx}.</td>'
            f'<td valign="top" style="vertical-align: top; text-align: justify; padding: 1pt 0;">{body_html}</td></tr>'
        )

    resolved_offer_notes = resolve_annexure_notes(
        annexure=effective_annexure,
        variant="offer",
        extra_data=overrides,
        joining_bonus=joining_bonus,
    )
    offer_main_entries = [(text, False) for text in resolved_offer_notes["main_notes"]]
    if resolved_offer_notes["joining_bonus_note"]:
        offer_main_entries.append((resolved_offer_notes["joining_bonus_note"], True))
    for extra_line in resolved_offer_notes["extra_notes"]:
        offer_main_entries.append((extra_line, False))

    ins_split_idx = None
    for idx, (entry_text, _is_html) in enumerate(offer_main_entries):
        lowered = entry_text.lower()
        if "benefits are as follows" in lowered or "insurance coverage" in lowered:
            ins_split_idx = idx
            break

    if ins_split_idx is not None:
        pre_entries = offer_main_entries[: ins_split_idx + 1]
        post_entries = offer_main_entries[ins_split_idx + 1 :]
    else:
        pre_entries = offer_main_entries
        post_entries = []

    offer_notes_pre_html = "".join(
        _offer_note_row(i + 1, text if is_raw else html_lib.escape(text))
        for i, (text, is_raw) in enumerate(pre_entries)
    )
    offer_notes_post_html = "".join(
        _offer_note_row(len(pre_entries) + i + 1, text if is_raw else html_lib.escape(text))
        for i, (text, is_raw) in enumerate(post_entries)
    )
    offer_fbp_notes_html = "".join(
        _offer_note_row(i + 1, html_lib.escape(text))
        for i, text in enumerate(resolved_offer_notes["fbp_notes"])
    )

    def _build_html(bg_img_html):
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
    @page {{
        size: letter;
        margin: 0.88in 0.88in 1.55in 0.88in;
    }}
    html, body {{
        font-family: "Source Sans Pro", Calibri, Arial, sans-serif;
        font-size: 9.5pt;
        color: #000000;
        line-height: 1.14;
        margin: 0;
        padding: 0;
        background-color: transparent;
    }}
    p, div, span {{
        background-color: transparent;
    }}
    .letterhead-bg {{
        position: fixed;
        top: -0.88in;
        left: -0.88in;
        width: 8.5in;
        height: 11in;
        z-index: -1;
    }}
    p.offer-p {{
        margin: 0 0 5pt 0;
        text-align: justify;
    }}
    .page-break {{
        page-break-after: always;
    }}
    .sig-block {{
        page-break-inside: avoid;
        break-inside: avoid;
        margin-top: 8pt;
    }}
    .text-right {{ text-align: right; }}
    .text-center {{ text-align: center; }}
    .text-left {{ text-align: left; }}
    .bold {{ font-weight: bold; }}
    table.doc-req-table {{
        width: 72%;
        margin: 0 auto 12pt auto;
        border-collapse: collapse;
        font-size: 10.5pt;
        table-layout: fixed;
    }}
    table.doc-req-table th, table.doc-req-table td {{
        border: 0.75pt solid #000000;
        padding: 5.5pt 10pt;
        vertical-align: middle;
        line-height: 1.2;
    }}
    table.annex-b-table {{
        width: 96%;
        margin: 12pt auto 10pt auto;
        border-collapse: collapse;
        font-size: 10.5pt;
        table-layout: fixed;
    }}
    table.annex-b-table td {{
        border: 0.75pt solid #000000;
        padding: 6.5pt 9pt;
        vertical-align: middle;
        line-height: 1.25;
        word-wrap: break-word;
    }}
    table.annex-c-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 8.4pt;
        margin-bottom: 4.5pt;
        table-layout: fixed;
    }}
    table.annex-c-table td {{
        border: 0.75pt solid #000000;
        padding: 2.4pt 6pt;
        vertical-align: middle;
        line-height: 1.12;
        word-wrap: break-word;
    }}
    .navy-cell {{
        background-color: #153D64;
        color: #FFFFFF;
        font-weight: bold;
    }}
    .subhdr-cell {{
        background-color: #BFBFBF;
        color: #000000;
        font-weight: bold;
    }}
    .cat-grey-cell {{
        background-color: #C5C6C6;
        color: #000000;
        font-weight: bold;
        text-align: center;
        vertical-align: middle;
        font-size: 8.3pt;
        line-height: 1.15;
    }}
    table.notes-table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 8.2pt;
        line-height: 1.15;
        margin-top: 2pt;
        margin-bottom: 4pt;
    }}
    table.notes-table td {{
        border: none;
    }}
    table.ins-table {{
        width: 90%;
        margin: 2pt 0 4pt 16pt;
        border-collapse: collapse;
        font-size: 8.2pt;
        line-height: 1.15;
    }}
    table.ins-table td {{
        border: none;
        padding: 1pt 4pt 1pt 0;
    }}
</style>
</head>
<body>
{bg_img_html}

<!-- ════════════════════════ PAGES 1-2: OFFER LETTER ════════════════════════ -->
<div style="margin-bottom: 7pt; font-weight: bold;">Date: {today_formatted}</div>
<div style="margin-bottom: 7pt; font-weight: bold; line-height: 1.2;">
    {addressed_name}<br>
    {address_html}
</div>
<div style="margin-bottom: 7pt; font-weight: bold;">Dear {addressed_name},</div>

<p class="offer-p">
    Knowcraft Analytics Private Limited (&ldquo;<strong>Company</strong>&rdquo;) is pleased to offer you the position of a <strong>{position_with_dept}</strong> based in <strong>{location}</strong>. We believe your skills and experience are an excellent match for our Company and we are excited with the prospect of you joining our organization on <strong>{joining_date_esc}</strong>. The detailed specification of your full-time employment is mentioned in Annexure B.
</p>
<p class="offer-p">
    A detailed role and responsibility for the position will be explained to you when you join us, and you will be required to enter into a detailed employment agreement. Upon successful completion of your probationary period, you will be appointed as a permanent employee of the Company. Your probation period will be for {probation_words} (&ldquo;<strong>Probation Period</strong>&rdquo;), and you will be deemed to be on probation till you receive the letter of confirmation in writing from the Human Resource Department (HRD).
</p>
<p class="offer-p">
    Your total cost to the company (&ldquo;<strong>CTC</strong>&rdquo;) is <strong>Rs. {_fmt_amt(ctc_a)}/-</strong>. The details of your compensation breakdown, including benefits, if any, are provided in the attached <u><strong>Annexure C</strong>.</u>
</p>
{working_hours_html}
<p class="offer-p">
    The Company expects all employees to maintain a professional appearance at all times. In the event you are working remotely and are required to attend meetings or calls, you are expected to be dressed in formal business attire, consistent with the Company&rsquo;s standards.
</p>
<p class="offer-p">
    During the term of your employment with the Company, you shall devote your full professional time and attention to the Company and shall not engage in any employment, business, or professional activity that competes with the Company or its affiliates, directly or indirectly, without prior written consent.
</p>
<p class="offer-p">
    Upon joining the Company, you are expected to remain in the employment of the Company for a minimum period of 1 (one) year (&ldquo;<strong>Commitment Period</strong>&rdquo;). Should you wish to terminate your employment before the completion of the Commitment Period, you may do so however, you acknowledge and agree that such early termination may cause the Company to suffer damage due to disruption in work processes, the time, effort, and resources invested in your training, and potential loss of business. In view of this you agree to compensate the Company for loss, disruption and costs incurred by the Company in accordance with the terms of employment agreement.
</p>
<p class="offer-p">
    Your employment may be terminated by either party by providing the notice period specified in <strong>Annexure B</strong> or payment in lieu thereof, subject to compliance with the Commitment Period.
</p>
<p class="offer-p">
    For a period of 2 (two) years following the termination of your employment, you shall not (i) solicit or induce any employee, consultant, or contractor of the Company to leave the Company, or (ii) solicit or establish business relationships with any existing or prospective clients of the Company for the purpose of offering services that are similar to or competitive with the services offered by the Company.
</p>
<p class="offer-p">
    This letter, along with the agreement setting out the terms and conditions of your employment to be entered into between you and the Company at the time of joining, will represent the entire agreement between you and the Company, and will supersede any and all prior representations or agreements, whether written or oral. This offer is contingent upon you agreeing to all such terms and conditions, including but not limited to any agreements relating to proprietary rights between you and the Company. This letter may not be modified or amended except by a written agreement signed by you and the Company.
</p>
<p class="offer-p">
    We wish to impress upon you that we do not want you to bring with you any confidential or proprietary material of any former employer, or to violate any other obligation to your former employers. Further, you represent that you are not subject to any restrictions that prevent you from working for the Company.
</p>
<p class="offer-p">
    This offer is conditional and is subject to receipt of a satisfactory report on all background checks including but not limited to your academic and professional qualification, experience, past employment details, references, and other matters.
</p>
<p class="offer-p">
    The present employment is offered to you based on information/particulars provided by you and in the event, if it is discovered at any stage that any information/ particulars and/or details provided by you are incorrect and /or any material information has been withheld/ suppressed, the offer and consequent appointment shall stand cancelled with immediate effect. The Company reserves the right to take recourse to any remedies available under the available laws in such an eventuality which may result in termination also.
</p>
<p class="offer-p">
    We request that you confirm your acceptance of this offer on or before <strong>48 hours</strong> as a token of your acceptance of the terms and conditions of your employment. Your signature below will acknowledge that you have read, understood, and agreed to the terms and conditions of this offer.
</p>
<p class="offer-p">
    Please note that the terms and conditions of your employment, including all elements of your compensation package, are completely confidential and are not to be disclosed to or discussed with anybody except your legal counsel, without the prior written authorization from the HRD.
</p>
<p class="offer-p">
    We are pleased that you will be joining our team. Congratulations and welcome to Knowcraft.
</p>

<div class="sig-block">
    <p style="margin: 12pt 0 28pt 0; text-align: left; font-size: 9.8pt; line-height: 1.25;">
        For <strong>Knowcraft Analytics Private Limited</strong>
    </p>
    <p style="margin: 0 0 18pt 0; text-align: left; font-size: 9.8pt; line-height: 1.3;">
        ______________________<br>
        Authorized Signatory<br>
        Knowcraft Analytics Private Limited
    </p>
    <p style="margin: 0 0 28pt 0; text-align: left; font-size: 9.8pt; line-height: 1.25;">
        Accepted and agreed to by:
    </p>
    <p style="margin: 0; text-align: left; font-size: 9.8pt; line-height: 1.3;">
        _______________________<br>
        Name: {candidate_name}
    </p>
    <div style="margin-top: 4pt; font-size: 9.8pt;">{date_line}</div>
</div>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 3: ANNEXURE A ════════════════════════ -->
<div class="text-center bold" style="font-size: 12pt; margin-top: 8pt; margin-bottom: 2pt;">Annexure A</div>
<div class="text-center bold" style="font-size: 12pt; text-decoration: underline; margin-bottom: 14pt;">JOINING FORMALITIES</div>
<p style="text-align: left; font-size: 10.5pt; margin: 0 0 10pt 0;">
    As a part of joining formality, you are required to submit the list of documents given below:
</p>

<table class="doc-req-table" width="72%" cellpadding="0" cellspacing="0">
    <colgroup><col style="width: 100%;"></colgroup>
    <tr>
        <td width="100%" bgcolor="#153D64" class="navy-cell text-center" style="width: 100%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">Documents Required</td>
    </tr>
    <tr><td>Passport size color photo</td></tr>
    <tr><td>Copy of Passport</td></tr>
    <tr><td>Copy of PAN card</td></tr>
    <tr><td>Copy of Election card or Driving License</td></tr>
    <tr><td>Copy of Aadhar Card</td></tr>
    <tr><td>Copy of all Degree Certificates</td></tr>
    <tr><td>Copy of all Final year Marksheets</td></tr>
    <tr><td>Last 3 months Payslip (If applicable)</td></tr>
    <tr><td>Copy of Resignation Letter (If applicable)</td></tr>
    <tr><td>Copy of Relieving Letter / Service Certificate (If applicable)</td></tr>
</table>

<p style="font-weight: bold; text-align: left; font-size: 10.5pt; margin: 0 0 10pt 0;">
    You are requested to report to the office on the first day ({joining_date_esc}) at {reporting_time_esc}.
</p>
<p style="text-align: left; font-size: 10.5pt; margin: 0;">
    If you wish to discuss any details of this offer, please feel free to contact us.
</p>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 4: ANNEXURE B ════════════════════════ -->
<p style="margin: 0 0 16pt 0; font-size: 1pt; line-height: 1pt;">&nbsp;</p>
<table class="annex-b-table" width="96%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 40%;">
        <col style="width: 60%;">
    </colgroup>
    <tr>
        <td colspan="2" bgcolor="#153D64" class="navy-cell text-center" style="background-color: #153D64; color: #FFFFFF; font-weight: bold; font-size: 11.5pt;">Annexure B</td>
    </tr>
    <tr>
        <td width="40%" class="bold" style="width: 40%;">Name:</td>
        <td width="60%" style="width: 60%;">{candidate_name}</td>
    </tr>
    <tr>
        <td width="40%" class="bold" style="width: 40%;">Designation:</td>
        <td width="60%" style="width: 60%;">{designation}</td>
    </tr>
    <tr>
        <td width="40%" class="bold" style="width: 40%;">Department:</td>
        <td width="60%" style="width: 60%;">{department or "&mdash;"}</td>
    </tr>
    <tr>
        <td width="40%" class="bold" style="width: 40%;">Date of Joining:</td>
        <td width="60%" style="width: 60%;">{joining_date_esc}</td>
    </tr>
    <tr>
        <td width="40%" class="bold" style="width: 40%;">Registered Office Address:</td>
        <td width="60%" style="width: 60%;">{resolved_branch_address}</td>
    </tr>
    <tr>
        <td width="40%" class="bold" style="width: 40%;">Probation Period:</td>
        <td width="60%" style="width: 60%;">{probation_period}</td>
    </tr>
    <tr>
        <td width="40%" class="bold" style="width: 40%;">Notice Period (On Probation):</td>
        <td width="60%" style="width: 60%;">{notice_probation}</td>
    </tr>
    <tr>
        <td width="40%" class="bold" style="width: 40%;">Notice Period (After Confirmation):</td>
        <td width="60%" style="width: 60%;">{notice_confirmation}</td>
    </tr>
</table>

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 5: ANNEXURE C ════════════════════════ -->
<table class="annex-c-table" width="100%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 24%;">
        <col style="width: 36%;">
        <col style="width: 20%;">
        <col style="width: 20%;">
    </colgroup>
    <tr>
        <td colspan="4" bgcolor="#153D64" class="navy-cell text-center" style="background-color: #153D64; color: #FFFFFF; font-weight: bold; font-size: 9.5pt;">ANNEXURE - C</td>
    </tr>
    <tr>
        <td colspan="4" bgcolor="#153D64" class="navy-cell text-center" style="background-color: #153D64; color: #FFFFFF; font-weight: bold; text-decoration: underline; font-size: 9pt;">Compensation &amp; Benefits Statement*</td>
    </tr>
    <tr>
        <td rowspan="2" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width: 24%; background-color: #C5C6C6;">Employee Details</td>
        <td width="36%" class="text-center bold" style="width: 36%;">Name:</td>
        <td colspan="2" width="40%" class="text-center bold" style="width: 40%;">{candidate_name}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center bold" style="width: 36%;">Designation:</td>
        <td colspan="2" width="40%" class="text-center bold" style="width: 40%;">{designation}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width: 60%; background-color: #BFBFBF;">A. Fixed Pay Components</td>
        <td width="20%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width: 20%; background-color: #BFBFBF;">Monthly Amount</td>
        <td width="20%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width: 20%; background-color: #BFBFBF;">Annual Amount</td>
    </tr>
    <tr>
        <td rowspan="2" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width: 24%; background-color: #C5C6C6;">Fixed Pay Components</td>
        <td width="36%" class="text-center" style="width: 36%;">Basic Salary (Incl. DA)</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(basic_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(basic_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Flexible Benefit Plan (FBP) (Table I)</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(total_fbp_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(total_fbp_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#153D64" class="navy-cell text-center" style="width: 60%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">Gross Fixed Compensation (A)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(gross_m)}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(gross_a)}</td>
    </tr>
</table>

<table class="annex-c-table" width="100%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 24%;">
        <col style="width: 36%;">
        <col style="width: 20%;">
        <col style="width: 20%;">
    </colgroup>
    <tr>
        <td colspan="2" width="60%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width: 60%; background-color: #BFBFBF;">B. Statutory Employer Contributions</td>
        <td width="20%" style="width: 20%; border-top: none; border-right: none; border-left: none; background-color: #FFFFFF;">&nbsp;</td>
        <td width="20%" style="width: 20%; border-top: none; border-right: none; border-left: none; background-color: #FFFFFF;">&nbsp;</td>
    </tr>
    <tr>
        <td rowspan="2" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width: 24%; background-color: #C5C6C6;">Statutory Employer Contributions</td>
        <td width="36%" class="text-center" style="width: 36%;">Employer PF</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_pf_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_pf_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Employer ESIC</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_esic_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_esic_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" class="text-center bold" style="width: 60%;">Total Statutory Employer Contributions (B)</td>
        <td width="20%" class="text-center bold" style="width: 20%;">{_fmt_amt(stat_b_m)}</td>
        <td width="20%" class="text-center bold" style="width: 20%;">{_fmt_amt(stat_b_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#153D64" class="navy-cell text-center" style="width: 60%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">C. Total Fixed Compensation (C = A+B)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(total_fixed_m)}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(total_fixed_a)}</td>
    </tr>
</table>

<table class="annex-c-table" width="100%" cellpadding="0" cellspacing="0">
    <colgroup>
        <col style="width: 24%;">
        <col style="width: 36%;">
        <col style="width: 20%;">
        <col style="width: 20%;">
    </colgroup>
    <tr>
        <td colspan="2" width="60%" bgcolor="#BFBFBF" class="subhdr-cell text-center" style="width: 60%; background-color: #BFBFBF;">D. VARIABLE PAY &amp; EMPLOYEE BENEFITS</td>
        <td width="20%" style="width: 20%; border-top: none; border-right: none; border-left: none; background-color: #FFFFFF;">&nbsp;</td>
        <td width="20%" style="width: 20%; border-top: none; border-right: none; border-left: none; background-color: #FFFFFF;">&nbsp;</td>
    </tr>
    <tr>
        <td rowspan="3" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width: 24%; background-color: #C5C6C6;">Variable Pay &amp; Employee Benefits</td>
        <td width="36%" class="text-center" style="width: 36%;">Insurance</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_ins_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_ins_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Variable Pay</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_var_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_var_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Gratuity</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_grat_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(emp_grat_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#153D64" class="navy-cell text-center" style="width: 60%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">Total Variable Pay &amp; Employee Benefits (D)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(var_d_m)}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(var_d_a)}</td>
    </tr>
</table>

<table class="annex-c-table" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom: 5pt;">
    <colgroup>
        <col style="width: 60%;">
        <col style="width: 20%;">
        <col style="width: 20%;">
    </colgroup>
    <tr>
        <td width="60%" class="text-center bold" style="width: 60%;">Total Cost to the Company (E = C+D)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(ctc_m)}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(ctc_a)}</td>
    </tr>
</table>

{f'<div class="bold" style="font-size: 8.5pt; margin-bottom: 2pt;">Notes:</div>' if (offer_notes_pre_html or offer_notes_post_html) else ''}
{f'<table class="notes-table" width="100%" cellpadding="0" cellspacing="0">{offer_notes_pre_html}</table>' if offer_notes_pre_html else ''}
{_build_insurance_benefits_table_html(designation_raw) if ins_split_idx is not None else ''}
{f'<table class="notes-table" width="100%" cellpadding="0" cellspacing="0">{offer_notes_post_html}</table>' if offer_notes_post_html else ''}

<div class="page-break"></div>

<!-- ════════════════════════ PAGE 6: TABLE I FBP STRUCTURE ════════════════════════ -->
<div class="text-center bold" style="font-size: 10.5pt; margin-top: 6pt; margin-bottom: 8pt;">
    Break up of Flexible Compensation
</div>
<p style="font-size: 9.2pt; text-align: justify; margin: 0 0 10pt 0;">
    Along with your Basic Salary and Provident Fund (PF), the following components are available in a way best suited for availing tax benefits.
</p>

<table class="annex-c-table" width="100%" cellpadding="0" cellspacing="0" style="font-size: 9pt; margin-bottom: 10pt;">
    <colgroup>
        <col style="width: 24%;">
        <col style="width: 36%;">
        <col style="width: 20%;">
        <col style="width: 20%;">
    </colgroup>
    <tr>
        <td colspan="4" bgcolor="#153D64" class="navy-cell text-center" style="background-color: #153D64; color: #FFFFFF; font-weight: bold; font-size: 9.5pt;">Table I</td>
    </tr>
    <tr>
        <td colspan="4" bgcolor="#153D64" class="navy-cell text-center" style="background-color: #153D64; color: #FFFFFF; font-weight: bold; text-decoration: underline;">FLEXIBLE BENEFIT PLAN (FBP) STRUCTURE</td>
    </tr>
    <tr>
        <td width="24%" bgcolor="#153D64" class="navy-cell text-center" style="width: 24%; background-color: #153D64; color: #FFFFFF;">&nbsp;</td>
        <td width="36%" bgcolor="#153D64" class="navy-cell text-center" style="width: 36%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">Description</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">Monthly Amount</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">Annual Amount</td>
    </tr>
    <tr>
        <td rowspan="7" width="24%" bgcolor="#C5C6C6" class="cat-grey-cell" style="width: 24%; background-color: #C5C6C6;">FLEXIBLE BENEFIT PLAN (FBP)</td>
        <td width="36%" class="text-center" style="width: 36%;">House Rent Allowance</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(hra_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(hra_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Children Education Allowance</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(child_edu_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(child_edu_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Internet Allowance</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(tel_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(tel_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Leave Travel Allowance</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(lta_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(lta_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Meal Coupon</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(meal_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(meal_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Conveyance Allowance</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(conveyance_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(conveyance_a)}</td>
    </tr>
    <tr>
        <td width="36%" class="text-center" style="width: 36%;">Self-Education Allowance</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(table1_self_edu_m)}</td>
        <td width="20%" class="text-center" style="width: 20%;">{_fmt_amt(table1_self_edu_a)}</td>
    </tr>
    <tr>
        <td colspan="2" width="60%" bgcolor="#153D64" class="navy-cell text-center" style="width: 60%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">Total FLEXIBLE BENEFIT PLAN (FBP)</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(total_fbp_m)}</td>
        <td width="20%" bgcolor="#153D64" class="navy-cell text-center" style="width: 20%; background-color: #153D64; color: #FFFFFF; font-weight: bold;">{_fmt_amt(total_fbp_a)}</td>
    </tr>
</table>

{f'<table class="notes-table" width="100%" cellpadding="0" cellspacing="0" style="font-size: 9pt; line-height: 1.25;">{offer_fbp_notes_html}</table>' if offer_fbp_notes_html else ''}

</body>
</html>"""

    pdf_bytes = _render_letterhead_html_pdf(
        _build_html(""),
        _build_html(letterhead_img_html),
        for_esign=for_esign,
        pagesize=letter,
    )

    safe = candidate_name_raw.replace(" ", "_").replace("/", "_")
    filename = f"Offer_Letter_{safe}.pdf"
    return (filename, pdf_bytes, "application/pdf")


# ─────────────────────────────────────────────────────────────────────────────
# Statutory Documents PDF Generation (Direct Zoho E-Sign)
# Mirrors files in Statutory Documents/
# ─────────────────────────────────────────────────────────────────────────────

STATUTORY_PDF_SOURCE_FILES = {
    "ISMS_1": {
        "filename": "3. IT Acceptable Usage Policy.pdf",
        "title": "IT Acceptable Usage Policy",
        "output_prefix": "IT_Acceptable_Usage_Policy",
        "statement": (
            "I confirm that I have received, read, and understood the Knowcraft Analytics "
            "Private Limited IT Acceptable Usage Policy (Document No. P-27, ISO 27001:2022) "
            "and agree to abide by all rules, monitoring disclosures, and enforcement terms "
            "contained therein."
        ),
    },
    "ISMS_2": {
        "filename": "4. ISMS Summary Policy.pdf",
        "title": "ISMS Summary Policy",
        "output_prefix": "ISMS_Summary_Policy",
        "statement": (
            "I confirm that I have received, read, and understood the Knowcraft Analytics "
            "Private Limited Information Security Management System (ISMS) Summary Policy "
            "(Document No. P-30, ISO 27001:2022) and agree to comply with all confidentiality, "
            "integrity, availability, and security obligations outlined therein."
        ),
    },
    "HANDBOOK": {
        "filename": "5. Handbook 2026.pdf",
        "title": "Employee Handbook 2026",
        "output_prefix": "Employee_Handbook_2026",
        "statement": (
            "I confirm that I have received, read, and understood the Knowcraft Analytics "
            "Private Limited Employee Handbook 2026 and agree to comply with all company "
            "policies, workplace guidelines, code of conduct, and employment procedures "
            "set forth therein."
        ),
    },
}


def _get_statutory_documents_dir():
    import os

    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "Statutory Documents",
    )


def _parse_date_value(raw_val):
    from datetime import date, datetime

    if isinstance(raw_val, datetime):
        return raw_val.date()
    if isinstance(raw_val, date):
        return raw_val
    text = str(raw_val or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%B %d, %Y", "%b %d %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text[:20], fmt).date()
        except ValueError:
            continue
    return None


def _compute_age_years(dob_raw, as_of_date):
    dob = _parse_date_value(dob_raw)
    if not dob or not as_of_date:
        return ""
    years = as_of_date.year - dob.year - (
        (as_of_date.month, as_of_date.day) < (dob.month, dob.day)
    )
    return str(years) if years > 0 else ""


def _format_permanent_address(raw_addr):
    if not raw_addr:
        return ""
    if isinstance(raw_addr, dict):
        full = (raw_addr.get("fullAddress") or "").strip()
        if full:
            return full
        parts = [
            str(raw_addr.get(k) or "").strip()
            for k in ("line1", "line2", "city", "state", "pincode", "country")
        ]
        return ", ".join(p for p in parts if p)
    return str(raw_addr).strip()


def _resolve_bond_duration_text(candidate, extra):
    explicit = str(extra.get("bond_duration") or extra.get("bond_years") or "").strip()
    if explicit:
        return explicit
    try:
        for fb in candidate.interview_feedbacks.all():
            raw = str(getattr(fb, "bond", None) or "").strip()
            if raw and raw.lower() not in {"no", "none", "na", "n/a", "-", "not applicable", "false", "0"}:
                if raw.lower() not in {"yes", "true", "applicable", "1"}:
                    return raw
    except Exception:
        pass
    return "Eighteen Months"


def resolve_statutory_candidate_context(
    candidate,
    annexure=None,
    reconfirmed_joining_date=None,
    branch_address=None,
    extra_data=None,
    use_kyc_ocr=True,
):
    """
    Resolve personal, job, KYC, and compensation details needed to render
    Knowcraft Statutory Documents without manual HR uploads.
    """
    import html as html_lib
    from django.conf import settings
    from django.utils import timezone
    from .zoho_sign import resolve_branch_location

    extra = dict(extra_data or {})
    if annexure is None:
        annexure = getattr(candidate, "salary_annexure", None)

    onboarding_form = None
    try:
        onboarding_form = getattr(candidate, "onboarding_form", None)
    except Exception:
        onboarding_form = None

    bgv = None
    try:
        bgv = getattr(candidate, "bgv", None)
    except Exception:
        bgv = None

    bgv_payload = getattr(bgv, "raw_initiation_payload", None) or {}
    if not isinstance(bgv_payload, dict):
        bgv_payload = {}

    candidate_name_raw = (getattr(candidate, "candidate_name", None) or "").strip() or "Candidate"
    designation_raw = (
        (extra.get("designation") or "").strip()
        or (annexure.designation if annexure and getattr(annexure, "designation", None) else None)
        or (
            candidate.job.designation.name
            if getattr(candidate, "job", None) and getattr(candidate.job, "designation", None)
            else None
        )
        or (onboarding_form.designation if onboarding_form and getattr(onboarding_form, "designation", None) else None)
        or "Associate"
    )

    department_raw = (extra.get("department") or "").strip()
    if not department_raw:
        try:
            department_raw = candidate.job.department.name or ""
        except Exception:
            department_raw = ""
    if not department_raw and onboarding_form:
        department_raw = (getattr(onboarding_form, "department", None) or "").strip()

    location_raw, resolved_branch_address_raw = resolve_branch_location(candidate, branch_address)
    if (extra.get("work_location") or "").strip():
        location_raw = extra["work_location"].strip()

    today = timezone.now().date()
    joining_date_raw = (
        reconfirmed_joining_date
        or extra.get("joining_date")
        or getattr(candidate, "joining_date", None)
        or getattr(onboarding_form, "joining_date", None)
        or today
    )
    joining_date_obj = _parse_date_value(joining_date_raw) or today
    joining_date_str = joining_date_obj.strftime("%B %d, %Y")

    team_raw = (extra.get("team") or "").strip()
    if not team_raw:
        try:
            team_raw = candidate.job.mrf.team or ""
        except Exception:
            team_raw = ""
    if not team_raw and onboarding_form:
        team_raw = (getattr(onboarding_form, "team", None) or "").strip()

    is_us_variant = _is_us_offer_variant(department_raw, team_raw, designation_raw)
    if is_us_variant:
        probation_period = "6 months"
        probation_words = "6 (six) months"
    else:
        probation_period = "3 months"
        probation_words = "3 (three) months"

    joining_bonus = _extract_joining_bonus(candidate, annexure, extra_data=extra)
    annexure_notes = resolve_annexure_notes(
        annexure=annexure,
        variant="salary_annexure",
        extra_data=extra,
        joining_bonus=joining_bonus,
    )

    notice_probation, notice_confirmation = resolve_notice_periods(
        candidate=candidate,
        overrides=extra,
        onboarding_form=onboarding_form,
    )

    pan_number = str(
        extra.get("pan_number")
        or (getattr(onboarding_form, "pan_number", None) if onboarding_form else None)
        or getattr(candidate, "pan_number", None)
        or ""
    ).strip()
    father_name = str(
        extra.get("father_name")
        or (getattr(onboarding_form, "father_name", None) if onboarding_form else None)
        or bgv_payload.get("fathersName")
        or ""
    ).strip()
    dob_raw = extra.get("dob") or bgv_payload.get("dob") or getattr(candidate, "dob", None)
    gender_raw = str(
        extra.get("gender")
        or (getattr(onboarding_form, "gender", None) if onboarding_form else None)
        or bgv_payload.get("gender")
        or ""
    ).strip()
    permanent_address = (
        _format_permanent_address(extra.get("permanent_address"))
        or (
            str(getattr(onboarding_form, "permanent_address_aadhar", None) or "").strip()
            if onboarding_form
            else ""
        )
        or _format_permanent_address(bgv_payload.get("permanentAddress"))
    )

    # Optional OCR fallback only when fields are missing and documents exist
    needs_kyc = not (pan_number and father_name and dob_raw and permanent_address)
    if use_kyc_ocr and needs_kyc and getattr(settings, "OPENAI_API_KEY", None):
        try:
            docs = getattr(candidate, "documents", None)
            if docs and (getattr(docs, "pan", None) or getattr(docs, "aadhaar", None)):
                from bgv.utils import extract_candidate_kyc_details

                kyc = extract_candidate_kyc_details(candidate) or {}
                pan_number = pan_number or str(kyc.get("pan_number") or "").strip()
                father_name = father_name or str(kyc.get("father_name") or "").strip()
                dob_raw = dob_raw or kyc.get("dob")
                gender_raw = gender_raw or str(kyc.get("gender") or "").strip()
                permanent_address = permanent_address or _format_permanent_address(kyc.get("address"))
        except Exception:
            pass

    if not permanent_address:
        permanent_address = (
            _format_permanent_address(bgv_payload.get("currentAddress"))
            or (getattr(onboarding_form, "current_address", None) or "").strip()
            or (getattr(candidate, "location", None) or getattr(candidate, "address", None) or "").strip()
            or "India"
        )

    form_age = getattr(onboarding_form, "age", None) if onboarding_form else None
    age_years = (
        str(extra.get("age") or extra.get("years") or "").strip()
        or (str(form_age).strip() if form_age is not None else "")
        or _compute_age_years(dob_raw, joining_date_obj)
    )

    gender_lower = gender_raw.lower()
    salutation_raw = str(extra.get("salutation") or "").strip()
    if not salutation_raw:
        if gender_lower in {"m", "male"}:
            salutation_raw = "Mr."
        elif gender_lower in {"f", "female"}:
            salutation_raw = "Ms."
        else:
            salutation_raw = "Mr./Ms."

    of_for_bond_raw = str(extra.get("of_for_bond") or "").strip()
    if not of_for_bond_raw:
        if salutation_raw.lower().startswith("mr.") and "ms" not in salutation_raw.lower():
            of_for_bond_raw = "S/o"
        elif salutation_raw.lower().startswith("ms."):
            of_for_bond_raw = "D/o"
        else:
            of_for_bond_raw = "S/o / D/o"

    work_email_raw = (
        getattr(candidate, "work_email", None)
        or getattr(candidate, "candidate_email", None)
        or ""
    ).strip()

    if annexure is None and getattr(candidate, "annual_ctc", None):
        from types import SimpleNamespace

        comp = compute_offer_compensation(SimpleNamespace(ctc_annual=candidate.annual_ctc))
    else:
        comp = compute_offer_compensation(annexure)

    bond_duration_raw = _resolve_bond_duration_text(candidate, extra)

    return {
        "candidate_name_raw": candidate_name_raw,
        "candidate_name": html_lib.escape(str(candidate_name_raw)),
        "designation_raw": str(designation_raw),
        "designation": html_lib.escape(str(designation_raw)),
        "department_raw": str(department_raw),
        "department": html_lib.escape(str(department_raw)),
        "location_raw": str(location_raw),
        "location": html_lib.escape(str(location_raw)),
        "resolved_branch_address": html_lib.escape(str(resolved_branch_address_raw)),
        "joining_date_obj": joining_date_obj,
        "joining_date_str": html_lib.escape(joining_date_str),
        "today_formatted": html_lib.escape(today.strftime("%B %d, %Y")),
        "probation_period": html_lib.escape(probation_period),
        "probation_words": html_lib.escape(probation_words),
        "notice_probation": html_lib.escape(notice_probation),
        "notice_confirmation": html_lib.escape(notice_confirmation),
        "pan_number": html_lib.escape(pan_number or "________________"),
        "father_name": html_lib.escape(father_name or "________________"),
        "age_years": html_lib.escape(age_years or "____"),
        "salutation": html_lib.escape(salutation_raw),
        "of_for_bond": html_lib.escape(of_for_bond_raw),
        "permanent_address": html_lib.escape(permanent_address),
        "bond_duration": html_lib.escape(bond_duration_raw),
        "work_email": html_lib.escape(work_email_raw or "—"),
        "comp": comp,
        "is_us_variant": is_us_variant,
        "annexure_notes": annexure_notes,
    }


def _statutory_base_css():
    return """
    @page {
        size: letter;
        margin: 0.90in 0.85in 1.55in 0.85in;
    }
    body {
        font-family: "Times New Roman", Times, Georgia, serif;
        font-size: 10.5pt;
        color: #000000;
        line-height: 1.32;
        margin: 0;
        padding: 0;
        background-color: transparent;
    }
    .letterhead-bg {
        position: fixed;
        top: -0.90in;
        left: -0.85in;
        width: 8.5in;
        height: 11in;
        z-index: -1;
    }
    p {
        margin: 0 0 8pt 0;
        text-align: justify;
    }
    .doc-title {
        font-size: 12.5pt;
        font-weight: bold;
        text-decoration: underline;
        text-align: center;
        margin-bottom: 14pt;
    }
    .section-title {
        font-weight: bold;
        text-decoration: underline;
        margin-top: 9pt;
        margin-bottom: 4pt;
    }
    ol.sa-list {
        margin: 4pt 0 6pt 0;
        padding-left: 18pt;
    }
    ol.sa-list > li {
        margin-bottom: 6pt;
        text-align: justify;
    }
    .sub-list {
        margin: 3pt 0 4pt 0;
        padding-left: 18pt;
        list-style-type: lower-alpha;
    }
    .sub-list > li {
        margin-bottom: 4pt;
        text-align: justify;
    }
    .roman-list {
        margin: 3pt 0 4pt 0;
        padding-left: 20pt;
        list-style-type: lower-roman;
    }
    .roman-list > li {
        margin-bottom: 3pt;
        text-align: justify;
    }
    .page-break {
        page-break-after: always;
    }
    table.offer-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 10.5pt;
        margin-bottom: 10pt;
        table-layout: fixed;
    }
    table.offer-table th, table.offer-table td {
        border: 0.75pt solid #000000;
        padding: 5pt 8pt;
        vertical-align: middle;
        word-wrap: break-word;
    }
    .navy-hdr, .navy-sub, .navy-cell {
        background-color: #153D64;
        color: #FFFFFF;
        font-weight: bold;
    }
    .subhdr-cell {
        background-color: #BFBFBF;
        color: #000000;
        font-weight: bold;
    }
    .grey-cell, .cat-grey-cell {
        background-color: #C5C6C6;
        color: #000000;
        font-weight: bold;
        text-align: center;
        vertical-align: middle;
    }
    table.annex-a-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 9.8pt;
        margin-bottom: 10pt;
        table-layout: fixed;
    }
    table.annex-a-table td {
        border: 0.75pt solid #000000;
        padding: 4.5pt 8pt;
        vertical-align: middle;
        word-wrap: break-word;
    }
    table.annex-c-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 8.6pt;
        margin-bottom: 6pt;
        table-layout: fixed;
    }
    table.annex-c-table td {
        border: 0.75pt solid #000000;
        padding: 2.5pt 6pt;
        vertical-align: middle;
        line-height: 1.15;
        word-wrap: break-word;
    }
    table.notes-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 8.5pt;
        line-height: 1.25;
        margin-bottom: 4pt;
    }
    table.notes-table td { border: none; }
    table.ins-table {
        width: 90%;
        margin: 2pt 0 5pt 16pt;
        border-collapse: collapse;
        font-size: 8.4pt;
        line-height: 1.2;
    }
    table.ins-table td {
        border: none;
        padding: 1.2pt 4pt 1.2pt 0;
    }
    .text-center { text-align: center; }
    .text-right { text-align: right; }
    .bold { font-weight: bold; }
    .sig-block {
        page-break-inside: avoid;
        margin-top: 14pt;
    }
    table.sig-table {
        width: 100%;
        border-collapse: collapse;
        margin-top: 14pt;
        page-break-inside: avoid;
    }
    table.sig-table td {
        border: 0.75pt solid #000000;
        padding: 8pt 10pt;
        vertical-align: top;
        width: 50%;
    }
    """


def _build_service_agreement_annex_b_html(ctx):
    """Build Annexure A & Annexure B (Compensation & Benefits + Table I FBP) matching Final SA_General / Final SA_US Taxation."""
    import html as html_lib

    c = ctx["comp"]
    cand = ctx["candidate_name"]
    desig = ctx["designation"]
    dept = ctx["department"]
    doj = ctx["joining_date_str"]
    reg_addr = ctx["resolved_branch_address"]
    probation = ctx["probation_period"]
    notice_prob = ctx["notice_probation"]
    notice_conf = ctx["notice_confirmation"]
    resolved_notes = ctx.get("annexure_notes") or resolve_annexure_notes(variant="salary_annexure")

    annex_a_html = _build_sa_annex_a_table_html(
        cand,
        desig,
        dept,
        doj,
        reg_addr,
        probation,
        notice_prob,
        notice_conf,
        table_class="annex-a-table",
    )
    comp_table_html = _build_sa_compensation_table_html(
        "ANNEXURE &ndash; B",
        cand,
        desig,
        c,
        table_class="annex-c-table",
    )
    notes_html = _build_main_notes_block_html(resolved_notes, html_lib_mod=html_lib, designation=desig)
    fbp_table_html = _build_sa_fbp_table_html(c, table_class="annex-c-table")

    fbp_entries = list(resolved_notes["fbp_notes"])
    if resolved_notes.get("separation_note"):
        fbp_entries.append(resolved_notes["separation_note"])
    fbp_notes_html = _render_note_rows_html(
        fbp_entries,
        start_index=1,
        td_num_style='width:4%; padding:2pt 4pt 2pt 2pt; border:none; vertical-align:top;',
        td_body_style='width:96%; padding:2pt 0; border:none; vertical-align:top; text-align:justify;',
        html_lib_mod=html_lib,
    )

    return f"""
<div class="page-break"></div>

{annex_a_html}

<div class="page-break"></div>

{comp_table_html}

{notes_html}

<div class="page-break"></div>

<div class="text-center bold" style="margin-bottom:6pt;font-size:10pt;">Break up of Flexible Compensation</div>
<p style="font-size:9pt;margin-bottom:8pt;">
    Along with your Basic Salary and Provident Fund (PF), the following components are available in a way best suited for availing tax benefits.
</p>

{fbp_table_html}

{f'<table class="notes-table" width="100%" cellpadding="0" cellspacing="0">{fbp_notes_html}</table>' if fbp_notes_html else ''}
"""


def generate_service_agreement_pdf(
    candidate,
    annexure=None,
    reconfirmed_joining_date=None,
    branch_address=None,
    extra_data=None,
    for_esign=True,
    use_kyc_ocr=True,
):
    """
    Generate the Knowcraft Service Agreement PDF matching Statutory Documents/1. JMS Format-Service Agreement.doc,
    including signature blocks for Authorized Signatory + Employee, Annexure A, and Annexure B.
    """
    ctx = resolve_statutory_candidate_context(
        candidate,
        annexure=annexure,
        reconfirmed_joining_date=reconfirmed_joining_date,
        branch_address=branch_address,
        extra_data=extra_data,
        use_kyc_ocr=use_kyc_ocr,
    )
    letterhead_uri = _get_letterhead_data_uri()
    letterhead_img_html = (
        f'<img src="{letterhead_uri}" class="letterhead-bg" alt="">'
        if letterhead_uri
        else ""
    )
    date_line = "Date:" if for_esign else f"Date: {ctx['today_formatted']}"
    annex_b_html = _build_service_agreement_annex_b_html(ctx)
    busy_periods_clause_html = (
        '<li><strong>Busy Periods.</strong> The Employee acknowledges that due to the nature of the '
        "Company&rsquo;s business, there may be certain busy periods during the financial year, including "
        'but not limited to tax season, audit closures and statutory filing deadlines, which may require '
        'the Employee to work beyond regular working hours, as reasonably necessary to meet client and '
        'operational requirements.</li>'
        if ctx.get("is_us_variant")
        else ""
    )

    def _build_html(bg_img_html):
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
{_statutory_base_css()}
</style>
</head>
<body>
{bg_img_html}

<div class="doc-title">SERVICE AGREEMENT</div>

<p>
    THIS SERVICE AGREEMENT (the &ldquo;Agreement&rdquo;) is made at Ahmedabad on this <strong>{ctx["joining_date_str"]}</strong> BY AND BETWEEN:
</p>
<p>
    <strong>KNOWCRAFT ANALYTICS PRIVATE LIMITED</strong>, a private limited company incorporated under the Companies Act, 1956 and having its registered office as specified in Annexure A (hereinafter referred to as the &ldquo;Company,&rdquo; which expression, unless it is repugnant to the subject of context thereof, shall be deemed to mean and include it successors and assigns); and
</p>
<p>
    <strong>{ctx["candidate_name"]}</strong>, an Indian national aged <strong>{ctx["age_years"]}</strong> years and currently residing at <strong>{ctx["permanent_address"]}</strong> (hereinafter referred to as the &ldquo;Employee,&rdquo; which expression unless it is repugnant to the subject or context thereof, shall be deemed to mean and include his/her heirs, executors, administrators and assigns.
</p>
<p>
    The Company and the Employee shall be hereinafter collectively referred to as &ldquo;Parties&rdquo; and individually as a &ldquo;Party.&rdquo;
</p>

<div class="section-title">WHEREAS</div>
<ol class="sa-list" style="list-style-type: disc;">
    <li>The Employee has expressed his/her desire to join the services of the Company and has made an application for employment along with his/her curriculum vitae for being employed in the Company for the designation of <strong>{ctx["designation"]}</strong>.</li>
    <li>The Company based on the representations made by the Employee has agreed to employ the Employee on the terms and conditions mentioned herein agreed between the Parties.</li>
    <li>The Employee acknowledges that as an employee of the Company, the Employee will be required to function in a designated role and in a unique environment. Consequently, the Employee is aware that for working efficiently for the Company, the Employee will require a considerable amount of orientation and acclimatization, before the Employee can be fully effective and productive.</li>
    <li>The Employee recognizes that the Company has to provide to the Employee specialized training in the relevant field and area of his/her working for which the Company may utilize its in-house training facilities or may outsource the training to a third party or may require the Employee to report to the training centre(s)/organizations as may be arranged by the Company either within India or abroad, and for period(s) as the Company may in its discretion deem necessary.</li>
    <li>The Employee further recognizes that during the period of training, orientation, and acclimatization and even thereafter, when the Company may require the Employee to acquire additional skills and efficiency, the Company will be required to spend a considerable amount of resources including his/her emoluments besides allowing the Employee to have access to the business secrets of the Company in several spheres.</li>
    <li>The Employee agrees that in the event of his/her committing the breach of the terms of this Agreement, the Company will have full liberty to proceed against the Employee for the criminal breach of trust and cheating without prejudice to its right to adopt civil recovery proceedings against the Employee under the terms and conditions of this Agreement.</li>
    <li>The Employee has agreed to execute this Agreement on the terms and conditions stated herein and accepted by the Employee. It is understood that the terms and conditions are bound to change from time-to-time and the Employee also agrees to be bound by the rules, regulations, policies, code of conduct etc. of the Company over and above the prevalent applicable laws.</li>
</ol>

<p class="bold" style="margin-top:8pt;">NOW THIS AGREEMENT WITNESSETH AND IT IS HEREBY AGREED BY AND BETWEEN THE PARTIES HERETO AS FOLLOWS:</p>

<ol class="sa-list">
    <li>
        <strong>Designation and Date of Appointment</strong>
        <p style="margin-top:3pt;">The date of commencement of employment shall be <strong>{ctx["joining_date_str"]}</strong> (the &ldquo;Effective Date&rdquo;) and shall continue unless terminated in accordance with the terms of this Agreement. The Employee is appointed on the basis of documents, curriculum vitae, proofs, information, etc. supplied by him/her. The Employee shall be a full-time employee of the Company and the Employee&rsquo;s designation shall be as per Annexure A.</p>
    </li>
    <li>
        <strong>Probation</strong>
        <ol class="sub-list">
            <li>The Employee shall be on probation for a period as specified in Annexure A, commencing from the Effective Date.</li>
            <li>Upon satisfactory completion of the probation period, the Employee&rsquo;s services shall be confirmed in writing, provided that if his/her performance is not found satisfactory, the period of probation may be extended by a further period not exceeding six (6) months. If the Employee&rsquo;s services are not confirmed in writing at the end of the initial period of probation and the service does not come to an end by an order of termination under Section 2.c, then his/her service shall be deemed to have been continued on probation for a further period of six (6) months and until confirmed in writing.</li>
            <li>During the period of probation, this Agreement may be terminated by either Party by giving written notice to the other Party for a period as specified in Annexure A. Notwithstanding the foregoing, the Company may terminate the services of the Employee by giving salary in lieu of notice period, and without assigning any reasons, at any time during the probation period, at the end of the initial period of probation, during the extended period or at the end of the extended period of probation.</li>
        </ol>
    </li>
    <li>
        <strong>Performance of Duties</strong>
        <p style="margin-top:3pt;">The Employee agrees that during the term of this Agreement, he/she shall devote his/her knowledge and skill for the development and growth of the Company to increase the revenue and profitability of the Company and shall perform his/her duties faithfully, sincerely, diligently and efficiently, subject to the direction of the senior executive of the Company. The Employee shall follow the code of conduct and other rules and regulations of the Company, as amended from time-to-time, for discharging his/her duties during his/her term of employment under this Agreement.</p>
    </li>
    <li>
        <strong>Location and Transfer</strong>
        <ol class="sub-list">
            <li>The Employee shall be based at <strong>{ctx["location"]}</strong> location.</li>
            <li>Notwithstanding Section 4.a, the Employee&rsquo;s services are transferable and the Company may transfer him/her at any time to any of its branches, project locations, divisions, departments or for deputation to any organization (including subsidiaries, sister concerns, associates) at any of their offices, branches, project locations, divisions, departments, etc. existing at present or in future, anywhere across the globe. The Employee may be also sent on deputation to the offices of clients of the Company as per nature and scope of work.</li>
            <li>In the event of such a transfer or deputation, details of the terms and conditions including modifications, if any, in the Employee&rsquo;s emoluments, shall be communicated to the Employee at the appropriate time. Notwithstanding anything contained herein, it is hereby clarified that the Employee&rsquo;s employment shall be with the Company alone, and the Employee shall not have any lien on employment with any affiliate or group company of the Company.</li>
        </ol>
    </li>
    <li>
        <strong>Emoluments</strong>
        <ol class="sub-list">
            <li>The Company shall pay the Employee as per the salary structure mentioned in Annexure B to this Agreement, which shall be payable by the Company in monthly or more frequent installments, subject to applicable tax withholdings.</li>
            <li>The Employee shall be entitled to leave as per the leave policy of the Company.</li>
            <li>The Employee shall be entitled to such other perquisites as may be customarily granted by the Company to Employees of similar rank and position, as per the Company&rsquo;s policies.</li>
            <li>The Employee&rsquo;s salary shall be reviewed based on the performance appraisal policy of the Company.</li>
        </ol>
    </li>
    <li>
        <strong>Shift and Working Hours</strong>
        <ol class="sub-list">
            <li>The Employee&rsquo;s working hours shall be as company policy. Subject to applicable laws, the Company may, at its sole discretion, change the working hours of the Employee by providing prior notice to the Employee.</li>
            <li>During the period of his/her employment, the Employee shall be punctual in attendance and diligent in his/her work and the Employee shall devote all his/her working time and the best of his/her abilities, exclusively for the benefit of the Company. The Employee further agrees to obey all orders of and carry out all duties entrusted to his/her from time-to-time by his/her Senior Executive. The Employee may be required to work such further hours as may be necessary to fulfill his/her duties or the needs of the business. Whenever possible, Senior Executive will give the Employee reasonable notice of any additional hours.</li>
            {busy_periods_clause_html}
        </ol>
    </li>
    <li>
        <strong>Superannuation</strong>
        <p style="margin-top:3pt;">The Employee will retire from the services of the Company on attaining the age of fifty-eight (58) years (last day of the month of his/her fifty-eighth (58th) birthday). For this purpose, the date of birth as declared at the time of appointment or as mentioned in passport shall be treated as final.</p>
    </li>
    <li>
        <strong>Non-Compete</strong>
        <ol class="sub-list">
            <li>During the period of his/her employment under this Agreement, the Employee shall not, directly or indirectly:
                <ol class="roman-list">
                    <li>enter into the employment</li>
                    <li>offer render any services to, any person, firm or body corporate engaged in any business who is offering its services to any of the clients of the Company or of any of its subsidiaries or affiliates; or</li>
                    <li>engage in a business on his/her own account offering services to any of the clients of the Company or of any of its subsidiaries or affiliates or any other business of any kind and/or render service to, any person, firm or body. For avoidance of doubt, during the period of employment, the Employee shall devote his/her full professional time and attention to provide services and perform such other duties as may be required by the Company and shall not engage (directly or indirectly) with any other person in any professional capacity, whether for profit or not;</li>
                    <li>become interested in any business offering services to any of the clients of the Company or of any of its subsidiaries or affiliates, directly or indirectly, as an individual, partner, shareholder, director, officer, principal, agent, employee, trustee, or any other relationship or capacity; or</li>
                    <li>solicit and/or offer his/her services for consideration or otherwise to any person, entity or body corporate separately or on behalf of the Company, without the prior authorization from the Company.</li>
                </ol>
            </li>
            <li>During his/her employment with the Company and until a period of two (2) years has elapsed post completion of his/her termination/acceptance of resignation from employment, the Employee shall not induce any employee or independent contractor of the Company to discontinue his/her service with the Company and/or offer such employee or independent contractor any kind of affiliations that may be equivalent to an offer of employment or agency or partnership or running any kind of business together which is in competition with the business of the Company.</li>
            <li>For a period of two (2) years commencing with the acceptance of his/her resignation and/or termination from employment, the Employee shall not solicit, or establish any business relationship with, any existing or prospective clients of the Company. It is broadly agreed between the Parties, that for the purpose of this Section 8.b, that a &ldquo;prospective client&rdquo; shall mean a person, entity or body corporate that has consulted or is consulting or is likely to consult with the Company and/or the Company has approached for the purpose of ascertaining the possibilities of availing the Company&rsquo;s services. The client shall continue to remain a prospective client, even if the Company is unable, at any point in time to provide the requisite services for which the process of consultation and/or negotiation had ensued between them.</li>
            <li>Each of the paragraphs contained in Clause 8 (Non-Compete) above constitute entirely separate and independent covenant. If any covenant is found to be invalid but would be valid if deleted in part or reduced in application, such covenant will apply with such deletion or modification as may be necessary to make it valid and enforceable and will not affect the validity or enforceability of any of the other covenants.</li>
        </ol>
    </li>
    <li>
        <strong>Confidentiality</strong>
        <ol class="sub-list">
            <li>During the period of employment under this Agreement, and at any time thereafter, the Employee shall not divulge or appropriate to his/her own use or to the use of others, in competition with the Company, any secret or Confidential Information or knowledge pertaining to the business of the Company, of any of its subsidiaries, obtained by him/her in any way while he/she was employed by the Company or by any of its subsidiaries, or of any clients of the Company. It is agreed between the Parties that the term &ldquo;Confidential Information&rdquo; shall mean trade secrets, data, or any other proprietary information of the Employer, each of its subsidiaries or affiliated companies and its clients. By way of illustration but not limitation, &ldquo;Confidential Information&rdquo; includes (i) inventions, trade secrets, ideas, processes, formulae, data, technical data, pricing data, programs, specifications, standards, manuals, reports, source, executable and object code, computer programs, computer software, computer databases, other works of authorship, know-how, improvements, discoveries, developments, designs, techniques relating to the business or proposed business of the Company and all information which the Employee will learn in the course of and in connection with the services performed under this Agreement regardless of the manner in which it has been furnished; (ii) business data, particularly relating to the expansion strategies, business plans, client roster, pricing, training strategies employed by the Company and other commercial terms; (iii) information regarding plans for research, development, new products and services, marketing and selling, business plans and strategies, budgets, unpublished financial information and statements, material non-public information about publicly traded securities, if any, licenses, prices and costs, suppliers, sales figures, operating procedures and customers that were learnt or discovered by the Employee during the term of this Agreement; (iv) information regarding the skills and compensation of other employees of the Company and internal Company procedures; (v) information not known to the Companies competitors nor intended by the Company for general dissemination and (vi) such other information, in tangible or intangible form, which might, fairly be considered to be of a confidential nature and which may be furnished by the Company to the Employee during the term of this Agreement, or otherwise disclosed by the Company, whether directly or indirectly, in connection with this Agreement, regardless of whether marked as &ldquo;confidential,&rdquo; &ldquo;restricted&rdquo; or other similar designation and whether or not such information is oral, written, printed, contained on computer disc or otherwise represented. The Employee undertakes not to retain any copies thereof electronically or otherwise.</li>
            <li>During the period of employment under this Agreement, and at any time thereafter, the Employee shall not take the Confidential Information outside the office premises.</li>
            <li>The Parties agree that the Confidential Information shall remain the sole property of the Company. Upon the termination of this Agreement, the Employee will immediately deliver to the Company all of the Confidential Information that the Employee may have in its possession or control.</li>
            <li>In the event the Employee is required to disclose any Confidential Information under a subpoena or inquiry issued by a court of competent jurisdiction or by a judicial, administrative, regulatory or governmental agency or legislative body under applicable law or government regulation, the Employee shall: (i) promptly notify the Company to allow the Company the maximum time to obtain protective or confidential treatment of the Confidential Information before it is disclosed, and provide the Company with all cooperation and assistance in obtaining protective or confidential treatment; (ii) disclose only the portion of the Confidential Information to the extent required to comply with applicable law or government regulation; and (iii) continue to maintain the confidentiality of the Confidential Information with respect to all other parties in accordance with this Agreement.</li>
            <li>Any action in contravention of Section 9 may give the Company a right to terminate this Agreement and pursue any legal action against the Employee which it may find suitable. Section 9 shall survive the cessation of employment under this Agreement and shall be effective indefinitely.</li>
        </ol>
    </li>
    <li>
        <strong>Intellectual Property</strong>
        <ol class="sub-list">
            <li>The Employee agrees that all materials, ideas, concepts, formats, suggestions, arrangements, packages, programs, copyrights, software, hardware, notes, records, drawings, designs, inventions, improvements, developments, discoveries, trade secrets and all other intellectual or industrial property rights (whether registered, capable of being registered or unregistered) (collectively, &ldquo;Intellectual Works&rdquo;) conceived, made or discovered by the Employee, solely or in collaboration with others during his/her employment under this Agreement, that the Employee may be directed to undertake, investigate or experiment with, or which the Employee may become associated with in work, investigation or experimentation in performing the services hereunder, are the sole and exclusive property of Company and shall assign such Intellectual Works by executing a deed of assignment in the form set out in Annexure C to this Agreement.</li>
            <li>The Employee shall hereby irrevocably waive all moral rights under the Copyright, Designs and Patents Act 1988 (and all similar rights in other jurisdictions) which he/she has or will have in any existing or future Intellectual Works.</li>
            <li>The Employee hereby irrevocably appoints the Company to be his/her representative to execute any instrument or and do any such thing and generally to use the Employee&rsquo;s name for the purpose of giving the Company or its nominee the benefit of Section 10 and acknowledge in favour of a third party that a certificate in writing signed by any Director or the Secretary of the Company that any instrument or act falls within the authority conferred by Section 10 shall be conclusive evidence that such is the case.</li>
        </ol>
    </li>
    <li>
        <strong>Company&rsquo;s Assets</strong>
        <p style="margin-top:3pt;">The Employee hereby agrees and undertakes to:</p>
        <ol class="sub-list">
            <li>safeguard and hold in trust all notes, notebooks, memorandums, papers, drawings, sketches, diagrams, formulas, designs, books, letters, lists, laptops, desk tops, mobiles, SIM cards, CDs, DVDs, diskettes, pen drives, hard disks, USB flash drives, floppies, other means disk storage or any other form of data storage including those of or pertaining to raw materials, finished products, goods-in-process, names of suppliers, names of purchasers, or dealers as also price lists of the Company&rsquo;s product or of things in which Company may be dealing in, or may be contemplating to deal in, and all other papers and documents, etc. of whatsoever nature and kind that may have come in possession of the Employee while in the employment of the Company (the &ldquo;Assets&rdquo;);</li>
            <li>not make copies of or to take extracts from any Assets belonging to the Company for any purpose other than those of the employment in the Company;</li>
            <li>not carry any Assets outside the premises of the Company; and</li>
            <li>deliver all Assets in his/her possession to his/her Senior Executive whenever called upon to do so and also on cessation of his/her employment and it shall not be competent for the Employee in such an eventuality to withhold any papers or documents of whatsoever nature on the ground that they relate to his/her employment directly or indirectly.</li>
        </ol>
    </li>
    <li>
        <strong>Reimbursement</strong>
        <p style="margin-top:3pt;">The Company will reimburse all reasonable out-of-pocket expenses incurred by the Employee during the operation of his/her day-to-day duties, subject to prior permission and production, within one (1) month, of written evidence of expenditure.</p>
    </li>
    <li>
        <strong>Termination</strong>
        <ol class="sub-list">
            <li>This Agreement may be amended or cancelled by mutual agreement of the Parties without the consent of any other person and, so long as the Employee is alive, no person, other than the Parties hereto, shall have any rights under or interest in this Agreement or the subject matter hereof.</li>
            <li>This Agreement shall terminate as of the earliest of:
                <ol class="roman-list">
                    <li>the date of the Employee&rsquo;s death;</li>
                    <li>the date on which the Company gives notice to the Employee if termination is for the Employee&rsquo;s gross misconduct resulting in material damage to the Company or willful and material breach of this Agreement, or due to a breach of the Company&rsquo;s policy (&ldquo;Cause&rdquo;);</li>
                    <li>the last day of the notice period, if the termination is by the Company for a reason apart from Cause; or</li>
                    <li>the last day of the notice period, if the termination is by the Employee.</li>
                </ol>
            </li>
            <li>In case of termination of the services of the Employee by the Company, the Company shall serve a notice in writing of such termination, and the Employee shall be required to serve the notice period as specified in Annexure A. Notwithstanding the foregoing, the Company may terminate the services of the Employee without any notice or pay in lieu thereof.</li>
            <li>In case the Employee voluntarily terminates his/her employment with the Company, he/she shall be required to serve a notice in writing to the Company declaring such voluntary termination, and serve the notice period or pay salary in lieu of notice period as specified in Annexure A.</li>
        </ol>
    </li>
    <li>
        <strong>Lawful Actions</strong>
        <ol class="sub-list">
            <li>The Employee agrees that in the event of his/her ceasing to be in the employment of the Company for any reason whatsoever (except as a result of death or permanent disability) and in the event of his/her inability to pay the Company any amount due to the Company, the Company shall have full liberty to take any one (1) or more of the following steps till such amount is paid:
                <ol class="roman-list">
                    <li>Legally restrain the Employee from doing any business similar to the business of the Company either on his/her own or in partnership or otherwise howsoever till all the amounts due to the Company are fully paid;</li>
                    <li>Legally restrain the Employee from taking up a job of whatsoever nature with any person, firm or organization carrying on business/activities similar to that of Company till all the amounts due to the Company are fully paid;</li>
                    <li>Lawfully withhold or adjust the Employee&rsquo;s emoluments towards salary, bonus allowance, leave travel, etc. and the Employee&rsquo;s provident fund due/clearance as may be legally permissible. For the purpose of such recovery/adjustment, the Employee hereby gives to the Company a lien over his/her dues/contribution as well as gratuity, superannuation or any other benefits available to his/her as Employee of the Company as may be legally permissible.</li>
                    <li>Lawfully withhold the issue of letter of service/character certificate and withhold return of the original testimonials (including diploma/degree, marks statement, passing certificates, school leaving certificates, certificates from the Employee&rsquo;s past employer, if any) of the Employee willingly deposited by the Employee with the Company to show his/her bonafides.</li>
                    <li>Lawfully request the government authorities for cancellation of the Company sponsored visa issued to the Employee consequent to the breach of conditions herein by the Employee; and the Company may lawfully and repeatedly write to/inform the new employer with whom the Employee may have taken up employment in contravention of this Agreement; as also others (through advertisement/notices), and the business partners/associates of such new employer; and all persons mentioned by the Employee as his/her &ldquo;References&rdquo; about the Employee contravening this Agreement and committing misconduct, criminal breach of trust/cheating; and about the Company&rsquo;s claim for liquidated damages and action/proceedings against the Employee for criminal breach of trust/cheating committed by the Employee.</li>
                </ol>
            </li>
            <li>The Employee is aware that non-fulfillment of the terms of this Agreement by the Employee whether in full or in part, would seriously affect the work and reputation of the Company and also cause financial loss to the Company besides loss of credibility due to lack of attention and focus, disruption of ongoing projects and cost of re-hiring and training the replacement of the Employee. The Employee is further aware and admits that such non-fulfillment would also amount to the Employee committing criminal breach of trust and cheating in respect of the emoluments received by him/her, from time-to-time, from the Company, during his/her tenure. The Employee agrees that in case he/she commits any breach of any of the terms of this Agreement or any policies of the Company he/she shall be liable to face action as available to the Company under the applicable laws.</li>
        </ol>
    </li>
    <li>
        <strong>Defaults</strong>
        <p style="margin-top:3pt;">The Company shall be the sole judge to decide whether or not a default is committed by the Employee. Any one (1) of the following shall constitute default on the part of the Employee:</p>
        <ol class="sub-list">
            <li>Unauthorized absence for a period of ten (10) days or more;</li>
            <li>Negligence during the training period and/or service thereafter;</li>
            <li>Lack of aptitude in the training programme or during the Employee&rsquo;s service with the Company;</li>
            <li>Unsatisfactory performance or breach of the terms of this Agreement, the letter of appointment, Company policies, guidelines or any other agreement entered into in pursuance of this Agreement;</li>
            <li>Refusal to accept overseas assignment/training when required by the Company;</li>
            <li>Refusal to be transferred/posted temporarily or permanently to any location of the Company or the offices of its clients, as per the Company&rsquo;s requirements;</li>
            <li>Non-compliance with or refusal of the Company&rsquo;s instructions;</li>
            <li>Breach of any rules, regulations, procedures or service conditions of the Company (the &ldquo;Company Rules&rdquo;) as may be in force from time-to-time, it being clearly understood and agreed by the Employee that the Employee shall abide by all the Company Rules as may be existing from time-to-time and the Employee shall abide by all amendments, made from time-to-time, by the Company in its absolute discretion to such Company Rules.</li>
            <li>If the employee is engaged in any activity which is illegal, unlawful, tantamount to moral turpitude or against the public policy of India.</li>
        </ol>
    </li>
    <li><strong>Remedies</strong><p style="margin-top:3pt;">The Employee acknowledges that the Company will suffer immediate, material, immeasurable, continuing and irreparable damage and may not have adequate monetary remedies if the Employee breaches the terms or conditions of this Agreement. The Employee acknowledges that the Company will be entitled to constitute and prosecute proceedings in any court of competent jurisdiction to prevent the Employee from violating any contractual or legal obligation or to compel performance of the Employee&rsquo;s obligations hereunder. Relief of injunction and/or specific performance shall be in addition to any remedy for damages which the Company may be entitled to.</p></li>
    <li><strong>Notice</strong><p style="margin-top:3pt;">Any communication or notice forwarded to the Employee by the Company by post to the last known residential address or e-mail address given by the Employee, as per the Company&rsquo;s record shall be deemed to be complete and effective service by the Company of such communication or notice to the Employee. The Employee may send a communication or notice permitted to be given under this Agreement if given in writing and sent by registered mail to the Company at its registered office.</p></li>
    <li><strong>Non-Assignment</strong><p style="margin-top:3pt;">The interests of the Employee under this Agreement are not subject to the claims of his/her creditors and may not be voluntarily or involuntarily assigned, alienated or encumbered.</p></li>
    <li><strong>Successors</strong><p style="margin-top:3pt;">This Agreement shall be binding upon, and inure to the benefit of, the Company and its successors and assigns and upon any person acquiring, whether by merger, consolidation, purchase of assets or otherwise, all or substantially all of the Company&rsquo;s assets and business.</p></li>
    <li><strong>Applicable Law</strong><p style="margin-top:3pt;">The provisions of this Agreement shall be construed in accordance with the laws of the Republic of India.</p></li>
    <li><strong>Waiver, Amendment and Modification</strong><p style="margin-top:3pt;">The waiver of a term or provision of this Agreement shall not be effective unless such waiver is in writing signed by the Company. No waiver by the Company of, or consent by the Company to, a breach by the Employee, shall constitute a waiver of, consent to or excuse of any other or subsequent breach by the Employee. This Agreement may be amended or modified only with the written consent of both the Employee and the Company. No oral waiver, amendment or modification shall be effective under any circumstances whatsoever.</p></li>
    <li><strong>Other agreements</strong><p style="margin-top:3pt;">The Company may, as per its policy in force from time-to-time require the Employee to sign additional agreement(s). The Employee hereby agrees to sign such agreement(s) as and when required as per the normal policy of the Company. Any other agreement signed by the Employee with the Company shall also remain effective and be in force and will run concurrently.</p></li>
    <li><strong>Inconsistency</strong><p style="margin-top:3pt;">In the event of there being an inconsistency between the terms and conditions of this Agreement and the terms and conditions of the letter of appointment or any other agreement signed by the Employee, the decision of the Company shall be final.</p></li>
    <li><strong>Severability</strong><p style="margin-top:3pt;">It is intended that each clause of this Agreement shall be viewed as separate and divisible and in the event that any clause shall be held to be invalid or unenforceable, the remaining clauses shall continue to be in full force and effect.</p></li>
    <li><strong>Background Verification:</strong><p style="margin-top:3pt;">This agreement states that the employee is aware that employment is conditional and is subject to receipt of a satisfactory report on all background checks including but not limited to your academic, professional qualification, experience, past employment details, references, and other matters.</p><p>The present employment is offered to you based on information/particulars provided by you and in the event, if it is discovered at any stage that any information/ particulars and/or details provided by you are incorrect and/or any material information has been withheld/suppressed, the offer and consequent appointment shall stand cancelled with immediate effect. The management further reserves rights to take recourse to any remedies available under the available laws in such an eventuality.</p></li>
    <li><strong>Jurisdiction</strong><p style="margin-top:3pt;">This Agreement is executed at Ahmedabad, Gujarat, subject to exclusive jurisdiction of courts in Ahmedabad, Gujarat. It is specifically clarified and agreed by both the Employee and the Company that in the event of any dispute or claim arising out of any action taken under this Agreement, only the courts in Ahmedabad, Gujarat shall have exclusive jurisdiction to entertain the same. Consequently, the jurisdiction of any court other than the courts of Ahmedabad, Gujarat is specifically excluded/barred.</p><p>It is further agreed that the Company at its sole discretion may refer the matter to an independent arbitrator(s) in the event of any dispute or claim arising out of or any action taken under this Agreement.</p></li>
    <li><strong>Survival</strong><p style="margin-top:3pt;">Sections 8, 9, 10, 14 and 16 to 26 of this Agreement shall survive termination of this Agreement.</p></li>
    <li><strong>Counterparts</strong><p style="margin-top:3pt;">This Agreement may be executed in two (2) or more counterparts, each of which shall be deemed an original, and said counterparts shall together constitute but one and the same agreement, binding upon both of the Parties hereto, notwithstanding that both of the Parties are not signatory to the original or the same counterpart.</p></li>
</ol>

<div class="sig-block">
    <p style="margin: 14pt 0 18pt 0;">
        <strong>IN WITNESS WHEREOF</strong> the parties hereto have signed this agreement on the day and year first hereinabove written.
    </p>
    <p style="margin: 16pt 0 32pt 0; text-align: left; line-height: 1.35;">
        For <strong>Knowcraft Analytics Pvt. Ltd.</strong>
    </p>
    <p style="margin: 0; text-align: left; line-height: 1.35;">
        ______________________<br>
        Authorized Signatory<br>
        Knowcraft Analytics Pvt. Ltd.
    </p>
    <p style="margin: 24pt 0 32pt 0; text-align: left; line-height: 1.35;">
        SIGNED AND DELIVERED BY THE<br>
        Within named Employee
    </p>
    <p style="margin: 0; text-align: left; line-height: 1.35;">
        _______________________<br>
        {ctx["salutation"]} {ctx["candidate_name"]}
    </p>
    <div style="margin-top: 8pt;">{date_line}</div>
</div>

{annex_b_html}

</body>
</html>"""

    pdf_bytes = _render_letterhead_html_pdf(
        _build_html(""),
        _build_html(letterhead_img_html),
        for_esign=for_esign,
        pagesize=letter,
    )
    safe = ctx["candidate_name_raw"].replace(" ", "_").replace("/", "_")
    return (f"Service_Agreement_{safe}.pdf", pdf_bytes, "application/pdf")


def generate_nda_pdf(
    candidate,
    reconfirmed_joining_date=None,
    branch_address=None,
    extra_data=None,
    for_esign=True,
    use_kyc_ocr=True,
):
    """
    Generate the Knowcraft Employee Non-Disclosure Agreement (NDA) PDF
    matching Statutory Documents/2. JMS Format-NDA.docx.
    """
    ctx = resolve_statutory_candidate_context(
        candidate,
        reconfirmed_joining_date=reconfirmed_joining_date,
        branch_address=branch_address,
        extra_data=extra_data,
        use_kyc_ocr=use_kyc_ocr,
    )
    letterhead_uri = _get_letterhead_data_uri()
    letterhead_img_html = (
        f'<img src="{letterhead_uri}" class="letterhead-bg" alt="">'
        if letterhead_uri
        else ""
    )
    date_line = "Date:" if for_esign else f"Date: {ctx['today_formatted']}"

    def _build_html(bg_img_html):
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
{_statutory_base_css()}
</style>
</head>
<body>
{bg_img_html}

<div class="doc-title">EMPLOYEE NON-DISCLOSURE AGREEMENT</div>

<p>
    This Non-Disclosure Agreement (the &ldquo;<u>Agreement</u>&rdquo;) is entered into on this day <strong>{ctx["joining_date_str"]}</strong> at Ahmedabad, Gujarat.
</p>
<p><u>BY AND BETWEEN</u>:</p>
<p>
    <strong>Knowcraft Analytics Private Limited</strong>, a Private Limited Company incorporated under the Companies Act, 1956 and having its registered office at 14th Floor, 1410, West Wing, Venus Stratum, Jhansi Ki Rani, Nr. GSRTC Bus Stop, Nehrunagar, Ahmedabad &ndash; 380015, Gujarat, India (hereinafter referred to as &ldquo;<u>Company</u>&rdquo;/ &ldquo;<u>Knowcraft</u>&rdquo;, which expression shall unless repugnant to the context or meaning thereof, include its successors in interests and assigns) of the FIRST PART.
</p>
<p><u>AND</u></p>
<p>
    <strong>{ctx["candidate_name"]}</strong>, an adult Indian resident, residing at <strong>{ctx["permanent_address"]}</strong> having PAN <strong>{ctx["pan_number"]}</strong> (hereinafter referred to as &ldquo;<u>Employee</u>&rdquo;/ &ldquo;<u>You</u>&rdquo;), which expression shall mean and include, unless repugnant to the context, his/her legal heirs and assigns of the SECOND PART.
</p>
<p>
    &ldquo;<strong>Knowcraft</strong>&rdquo; and the &ldquo;<strong>Employee</strong>&rdquo; shall together be referred to as &ldquo;<strong>Parties</strong>&rdquo;.
</p>
<p>
    In consideration of the commencement of Employee&rsquo;s employment with Knowcraft and the compensation that will be paid, Employee and Knowcraft agree as follows.
</p>

<ol class="sa-list">
    <li>
        <u>Employment</u>:
        <p style="margin-top:3pt;">Knowcraft has employed the Employee, vide employment agreement dated <strong>{ctx["joining_date_str"]}</strong> (&ldquo;Employment Agreement&rdquo;) executed by and between both the Parties, which shall govern the employment of the Employee. In addition to the terms mentioned in the Employment Agreement, the Employee agrees and undertakes to be bound by the terms mentioned in this Agreement till the time of termination of his/her/their employment with Knowcraft or in specific cases, beyond the term of employment. In case of any conflicting terms between this Agreement and Employment Agreement, the terms of Employment Agreement shall have precedence.</p>
    </li>
    <li>
        <u>Definition of &lsquo;Confidential Information&rsquo;</u>:
        <p style="margin-top:3pt;">&ldquo;<u>Confidential Information</u>&rdquo; for the purpose of this Agreement means all information disclosed to the Employees by or on behalf of Knowcraft, either directly or indirectly, and either in writing or orally, relating to, business concepts and plans of Knowcraft.</p>
        <p>Confidential Information shall include, any product and services that Knowcraft provides to a third-party client, client details, client or their end-client processes and procedures, client or their data, any data shared by client including their data or data of third parties, record keeping, personal, legal or financial data information; information related to actual and potential customers; business plans; marketing materials and strategies; existing employees&rsquo; names and personal information; and other relevant business information and if disclosed by Knowcraft and/or client(s) of Knowcraft to the Employee either directly or indirectly in any form whatsoever (including, but not limited to, in writing, in machine readable or other tangible form, orally or visually).</p>
    </li>
    <li>
        <u>Non-Disclosure</u>:
        <p style="margin-top:3pt;">Employee agrees that, except as directed by Knowcraft, the Employee will not at any time whether during or after his/her/their employment with Knowcraft, disclose to any person or use any Confidential Information, or permit any person to examine and/or make copies of any documents which contain or are derived from Confidential Information, whether prepared by the Employee or otherwise coming into the Employee&rsquo;s or control, without the prior written permission of Knowcraft.</p>
    </li>
    <li>
        <u>Return of Confidential Information:</u>
        <p style="margin-top:3pt;">The Employee agrees that if requested by Knowcraft, the Employee shall destroy or return to Knowcraft such documents and other records of Confidential Information or any of it in any form that has been supplied to the Employee. If required, Knowcraft may request the Employee to certify in writing that it has complied with this obligation.</p>
    </li>
    <li>
        <u>Use Limitation:</u>
        <p style="margin-top:3pt;">Employee shall not use the Confidential Information for purposes of unfair or improper competition. Employee agree not to copy, alter, modify, disassemble, reverse engineer or decompile herein any of the materials unless permitted in writing by Knowcraft. The Employee shall not disclose any Confidential Information to any third party, including family members, to any employment affiliates, and/or consultants of Knowcraft. The use of any Confidential Information in any manner without the Knowcraft&rsquo; prior written consent may lead to disciplinary action, including termination of employment, as per the &lsquo;Disciplinary Policy&rsquo; of Knowcraft.</p>
    </li>
    <li>
        <u>Knowcraft&rsquo; Trade Secrets:</u>
        <p style="margin-top:3pt;">In the performance of Employee&rsquo;s duties with Knowcraft, Employee will be exposed to Knowcraft&rsquo; trade secrets, which shall be a part of Confidential Information. In addition to the Clause 2, &ldquo;<u>Confidential Information</u>&rdquo; includes: -</p>
        <ol class="sub-list">
            <li>technical information concerning Knowcraft&rsquo; products and services, including financial models and valuation reports, Discounted Cash Flow (DCF) models, asset-based valuation, and comparable analysis, business projections, growth strategies, and sensitivity analysis, details of mergers, acquisitions, and investment valuations, balance sheets, profit &amp; loss statements, and cash flow statements, general ledgers and trial balances, bank statements and reconciliations, product know-how, formulas, designs, devices, diagrams, software code, test results, processes, inventions, details relating to product development, technical memoranda and correspondence, formula, compositions, systems, techniques, inventions, machines, computer programs and research projects, accounting, financial details, human resource database including contact details of employees, client database including contact details of client, company emails, chat files and other communication details and user credentials including but not limited to user names, passwords, secret questions, secret answers, key pairs and every other identification, authentication and authorization details given on Knowcraft&rsquo;s and its client&rsquo;s computer systems and network;</li>
            <li>information concerning Knowcraft&rsquo; business, including its existing and upcoming products, services, business strategy, terms of engagement with its vendors, suppliers, consultants or customers or prospective customers, pricing data, budget, cost information, profits, sales information, accounting and unpublished financial information, business plans, markets and marketing methods, customer lists and customer information, purchasing techniques, supplier lists and supplier information and advertising strategies;</li>
            <li>information concerning Knowcraft&rsquo; employees, including salaries, strengths, weaknesses and skills;</li>
            <li>training data, particularly documents, videos, processes, multimedia files, presentations and any such training resources that the Employee gains access to during his/her/their association with Knowcraft;</li>
            <li>any data, documents, sketches, designs, plans, drawings, photographs, reports, communication, technical information, information about intellectual property rights, user information, compilation, subscription details, asset information, know-how, research and development, internal policies;</li>
            <li>Intellectual property of Knowcraft, that means and includes, without limitation, any patents, copyrights, trademarks, trade secrets, service marks, database right, design right, moral right or any other property rights (in each case, whether registered or not and including applications for registration, if any) that grant similar rights as the foregoing, anywhere in the world, which is created, conceived, developed, improved upon or contributed to by the Employee during the course of Employment;</li>
            <li>security information (including passwords, login credentials) used to access any resource owned or operated by Knowcraft, its affiliates, clients or third-party agents;</li>
            <li>data of or about the Knowcraft or its vendors, suppliers&rsquo; customers or prospective customers, employees, advisors, mentors, service providers or consultants or co-venture partners;</li>
            <li>client or user data, user credits, user analytics, user preferences, feedback information;</li>
            <li>any other information not generally known to the public which, if misused or disclosed, could reasonably be expected to adversely affect Knowcraft&rsquo; business;</li>
            <li>any information which may be reasonably understood by its nature, or by the context of its disclosure, to be confidential; and</li>
            <li>original information supplied by Knowcraft or information provided to Knowcraft by third parties which Knowcraft is obligated to keep confidential.</li>
        </ol>
    </li>
    <li>
        <u>Confidential Information of Others:</u>
        <ol class="sub-list">
            <li>Employee will not disclose to Knowcraft, use in Knowcraft&rsquo;s business, or cause Knowcraft to use, any trade secret of others.</li>
            <li>Employee will not (except in the normal course of the Knowcraft&rsquo;s business) publish any article or statement, deliver any lecture or broadcast or make any communication to the press, including magazine publication relating to the Knowcraft&rsquo;s business or to any matter with which Knowcraft may be concerned, without obtaining prior written permission from Knowcraft.</li>
            <li>Employee will be required to maintain utmost secrecy in respect of project documents, commercial offer, and design documents, project cost-estimation, technology, software packages license, Knowcraft&rsquo;s policies, Knowcraft&rsquo;s patterns and trade mark.</li>
            <li>Employee will not contact any current or prospective client of Knowcraft for personal reasons, personal business or any other purpose in future unless communicated to Knowcraft in writing and acknowledged.</li>
        </ol>
    </li>
    <li>
        <u>General Provisions:</u>
        <ol class="sub-list">
            <li>Relationships: Nothing contained in this Agreement shall be deemed to make Employee a partner of Knowcraft for any purpose.</li>
            <li>Severability: If a court finds any provision of this Agreement invalid or unenforceable, the remainder of this Agreement shall be interpreted so as best to effect the intent of Knowcraft and Employee.</li>
            <li>Integration: This Agreement expresses the complete understanding of the Parties with respect to the subject matter and supersedes all prior proposals, agreements, representations and understandings. This Agreement may not be amended except in a writing signed by both Knowcraft and Employee.</li>
            <li>Waiver: The failure to exercise any right provided in this Agreement shall not be a waiver of prior or subsequent rights.</li>
            <li>Injunctive Relief: If the Employee misappropriates any of the Confidential Information in violation of this Agreement, Knowcraft shall be entitled to damages and injunctive relief, in addition to any other remedies at law or equity, to enforce such provisions.</li>
            <li>Indemnity: Employee agrees to indemnify, hold harmless and defend Knowcraft against any and all losses, damages, claims, costs or expenses (including reasonable attorneys&rsquo; fee and third party claims) incurred or suffered by Knowcraft as a result of Employee&rsquo;s breach of this Agreement and Employment Agreement.</li>
            <li>Governing Law: This Agreement shall be governed in accordance with the laws of Republic of India.</li>
            <li>Jurisdiction: This Agreement shall be governed by the laws of India, and the courts at Ahmedabad, Gujarat, India shall have exclusive jurisdiction in relation to all matters concerning, arising out of or relating to this Agreement.</li>
            <li>Successors &amp; Assigns: This Agreement shall bind each party&rsquo;s heirs, successors and assigns. Knowcraft may assign this Agreement to any party at any time. Employee shall not assign any of his or her rights or obligations under this Agreement without Knowcraft&rsquo; prior written consent. Any assignment or transfer in violation of this section shall be void.</li>
        </ol>
    </li>
</ol>

<table class="sig-table" width="100%" cellpadding="0" cellspacing="0">
    <tr>
        <td>
            <div style="margin-bottom:34pt;">
                For and on behalf of-<br>
                <strong>Knowcraft Analytics Private Limited</strong>
            </div>
            <div>______________________</div>
            <div>Authorized Signatory</div>
        </td>
        <td>
            <div style="margin-bottom:34pt;">
                By-<br>
                <strong>{ctx["candidate_name"]}</strong>
            </div>
            <div>______________________</div>
            <div>{ctx["candidate_name"]}</div>
            <div style="margin-top:6pt;">{date_line}</div>
        </td>
    </tr>
</table>

</body>
</html>"""

    pdf_bytes = _render_letterhead_html_pdf(
        _build_html(""),
        _build_html(letterhead_img_html),
        for_esign=for_esign,
        pagesize=letter,
    )
    safe = ctx["candidate_name_raw"].replace(" ", "_").replace("/", "_")
    return (f"NDA_{safe}.pdf", pdf_bytes, "application/pdf")


def generate_bond_pdf(
    candidate,
    reconfirmed_joining_date=None,
    branch_address=None,
    extra_data=None,
    for_esign=True,
    use_kyc_ocr=True,
):
    """
    Generate the Knowcraft Employment Bond PDF matching Statutory Documents/6. JMS Format-Bond.docx.
    """
    ctx = resolve_statutory_candidate_context(
        candidate,
        reconfirmed_joining_date=reconfirmed_joining_date,
        branch_address=branch_address,
        extra_data=extra_data,
        use_kyc_ocr=use_kyc_ocr,
    )
    letterhead_uri = _get_letterhead_data_uri()
    letterhead_img_html = (
        f'<img src="{letterhead_uri}" class="letterhead-bg" alt="">'
        if letterhead_uri
        else ""
    )
    date_line = "Date:" if for_esign else f"Date: {ctx['today_formatted']}"

    def _build_html(bg_img_html):
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
{_statutory_base_css()}
body {{
    font-family: "Source Sans Pro", Arial, Helvetica, sans-serif;
    font-size: 10pt;
    line-height: 1.35;
}}
</style>
</head>
<body>
{bg_img_html}

<div class="doc-title">EMPLOYMENT BOND</div>

<p>
    KNOW ALL MEN by these I present that I, <strong>{ctx["salutation"]} {ctx["candidate_name"]}</strong> {ctx["of_for_bond"]}, <strong>Mr. {ctx["father_name"]}</strong>, r/o, <strong>{ctx["permanent_address"]}</strong> aged <strong>{ctx["age_years"]}</strong> years and presently at <strong>{ctx["location"]}</strong>, am hereby and firmly bound to Knowcraft Analytics Pvt. Ltd., a Company incorporated under the provisions of The Companies Act, 1956 having its registered office at 14th Floor, 1410, West Wing, Venus Stratum, Jhansi Ki Rani, B/H GSRTC Bus Stop, Nehrunagar, Ahmedabad, Gujarat - 380015. (hereinafter referred to as the &ldquo;Company&rdquo;) which expression shall unless repugnant to the context and meaning thereof include its successors and assigns, in the sum equivalent to 12 months&rsquo; salary (the term &ldquo;salary&rdquo; means Basic + Dearness Allowance &ldquo;D.A.&rdquo;) to be paid to the Company or their successors and assigns for which payments is to be truly and faithfully made bind myself and also heirs, executors, administrators and representatives.
</p>
<p>
    WHEREAS the above Company has considered my application and has agreed to take me into its services as an <strong>{ctx["designation"]}</strong> on the terms and conditions contained in the letter of appointment and Service Agreement dated <strong>{ctx["joining_date_str"]}</strong> and upon my executing a bond in favor of the Company for an amount and on terms and conditions herein under contained.
</p>
<p>
    WHEREAS I am fully conscious and understand that the nature of my job in the Company requires sound professional companies and to develop, enhance and to keep &amp; maintain the competitive desired level of competence and sharpening of the skills, the Company has to deploy organizational resources, both monetary and others. Hence, I feel morally, contractually and otherwise obliged to serve the Company for a reasonable period with a sense of undying commitment. Accordingly, I undertake to serve the Company for a period of at least <strong>{ctx["bond_duration"]}</strong> excluding notice period, from the date of execution of this bond.
</p>
<p>
    However, in case I wish to leave the services of the Company during the currency and before the expiry of the period mentioned above, then I bind myself to the following obligations on my part.
</p>
<ol class="sa-list" style="margin-left:4pt;">
    <li>I shall serve a notice after the completion of bond period in writing to this effect to the Company as mentioned in Service Agreement and</li>
    <li>I shall pay a sum of money to the Company as a compensation being an amount equivalent to twelve months&rsquo; salary (the term &ldquo;salary&rdquo; means Basic + D.A.)</li>
</ol>
<p>
    I also understand, agree and do hereby undertake that I will not create or cause to create such circumstances by way of malpractices or any other means or modes which leaves the Company with no other option except to terminate my employment. In such event my services/ employment shall be liable to be terminated and I shall bear all those effects, impact, and incidence as if I had resigned and consequentially shall be liable to fulfill all aforesaid obligations.
</p>
<p>
    Further undertake that during my employment with the Company or even thereafter I shall not misuse or disclose the skill, art, knowledge, techniques, information, business, strategies, trade secrets etc. acquired during the said employment or other significant/vital information relating to the Company to its detriment.
</p>
<p>
    The above written bond is unconditional and its legal consequences and liabilities have been fully understood by me, and the same has been signed and executed by me out of my own free will and without any undue influence, coercion, mistake, fraud or misrepresentation and after forming rational judgment as to its effect upon my interest.
</p>

<div class="sig-block">
    <p style="margin: 14pt 0 28pt 0; text-align: left;">
        Signed and executed by me at Ahmedabad on <strong>{ctx["joining_date_str"]}</strong>
    </p>
    <p style="margin: 0; text-align: left; line-height: 1.35;">
        ______________________<br>
        ({ctx["salutation"]} {ctx["candidate_name"]})
    </p>
    <div style="margin-top: 6pt; margin-bottom: 24pt;">{date_line}</div>

    <p style="margin: 26pt 0 0 0; text-align: left; line-height: 1.35;">
        ______________________<br>
        (Ms. Nikita Kulabker)
    </p>

    <div style="margin-top: 22pt; text-align: center; font-weight: bold;">FOR OFFICIAL USE</div>
    <p style="margin-top: 6pt; margin-bottom: 28pt; text-align: left;">
        Bond checked and found in order hence accepted.
    </p>
    <p style="margin: 0; text-align: right; line-height: 1.35;">
        ______________________<br>
        (Mr. Pratik Shah)
    </p>
</div>

</body>
</html>"""

    pdf_bytes = _render_letterhead_html_pdf(
        _build_html(""),
        _build_html(letterhead_img_html),
        for_esign=for_esign,
        pagesize=letter,
    )
    safe = ctx["candidate_name_raw"].replace(" ", "_").replace("/", "_")
    return (f"Employment_Bond_{safe}.pdf", pdf_bytes, "application/pdf")


def _build_policy_acknowledgment_page(ctx, meta):
    """Build a crisp 1-page ReportLab Employee Acknowledgment & Signature PDF page."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter as letter_size

    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter_size)
    page_w, page_h = letter_size
    navy = colors.HexColor("#134F9D")
    light_bg = colors.HexColor("#F4F7FB")
    border = colors.HexColor("#CBD5E1")
    dark_text = colors.HexColor("#0F172A")
    muted = colors.HexColor("#475569")

    # Top header banner
    c.setFillColor(navy)
    c.rect(50, page_h - 95, page_w - 100, 44, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 13)
    c.drawCentredString(page_w / 2, page_h - 69, "KNOWCRAFT ANALYTICS PRIVATE LIMITED")
    c.setFont("Helvetica", 9.5)
    c.drawCentredString(page_w / 2, page_h - 85, "EMPLOYEE ACKNOWLEDGMENT & E-SIGNATURE SIGN-OFF")

    # Document Title
    c.setFillColor(dark_text)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(50, page_h - 135, f"Document: {meta['title']}")

    # Employee details box
    box_top = page_h - 155
    row_h = 24
    rows = [
        ("Employee Name", ctx["candidate_name_raw"]),
        ("Designation", ctx["designation_raw"]),
        ("Department", ctx["department_raw"] or "—"),
        ("Work Email", ctx["work_email"] or "—"),
        ("Date of Joining", ctx["joining_date_str"]),
    ]
    box_h = row_h * len(rows)
    c.setStrokeColor(border)
    c.setLineWidth(0.75)
    for idx, (lbl, val) in enumerate(rows):
        y = box_top - (idx + 1) * row_h
        c.setFillColor(light_bg if idx % 2 == 0 else colors.white)
        c.rect(50, y, 150, row_h, fill=1, stroke=1)
        c.setFillColor(colors.white)
        c.rect(200, y, page_w - 250, row_h, fill=1, stroke=1)
        c.setFillColor(muted)
        c.setFont("Helvetica-Bold", 9.5)
        c.drawString(60, y + 8, lbl)
        c.setFillColor(dark_text)
        c.setFont("Helvetica", 9.5)
        c.drawString(210, y + 8, str(val)[:70])

    # Acknowledgment statement (word-wrapped cleanly)
    from textwrap import wrap

    y_text = box_top - box_h - 36
    c.setFont("Helvetica-Bold", 10.5)
    c.setFillColor(navy)
    c.drawString(50, y_text, "Declaration & Acceptance")
    y_text -= 22

    c.setFont("Helvetica", 10)
    c.setFillColor(dark_text)
    for line in wrap(meta["statement"], width=92):
        c.drawString(50, y_text, line)
        y_text -= 15

    # Candidate Signature block with clean clearance for Zoho Sign widgets
    y_sig_hdr = y_text - 34
    c.setFont("Helvetica-Bold", 10)
    c.drawString(50, y_sig_hdr, "Accepted and acknowledged by:")

    y_underline = y_sig_hdr - 52
    c.setFont("Helvetica", 10.5)
    c.drawString(50, y_underline, "__________________________")
    c.drawString(50, y_underline - 16, ctx["candidate_name_raw"])
    c.drawString(50, y_underline - 34, "Date:")

    c.save()
    buf.seek(0)
    return buf.read()


def generate_statutory_policy_ack_pdf(
    candidate,
    doc_type,
    reconfirmed_joining_date=None,
    branch_address=None,
    extra_data=None,
    for_esign=True,
):
    """
    Load a static PDF from Statutory Documents/ (ISMS_1, ISMS_2, or HANDBOOK)
    and append an Employee Acknowledgment & Signature page for Zoho Sign.
    """
    import os
    from pypdf import PdfReader, PdfWriter

    meta = STATUTORY_PDF_SOURCE_FILES.get(doc_type)
    if not meta:
        raise ValueError(f"Unsupported static statutory doc_type: {doc_type}")

    source_path = os.path.join(_get_statutory_documents_dir(), meta["filename"])
    if not os.path.exists(source_path):
        raise FileNotFoundError(f"Statutory PDF not found at {source_path}")

    ctx = resolve_statutory_candidate_context(
        candidate,
        reconfirmed_joining_date=reconfirmed_joining_date,
        branch_address=branch_address,
        extra_data=extra_data,
        use_kyc_ocr=False,
    )
    ack_bytes = _build_policy_acknowledgment_page(ctx, meta)

    writer = PdfWriter()
    with open(source_path, "rb") as f:
        src_reader = PdfReader(f)
        for page in src_reader.pages:
            writer.add_page(page)
    ack_reader = PdfReader(BytesIO(ack_bytes))
    for page in ack_reader.pages:
        writer.add_page(page)

    out_buf = BytesIO()
    writer.write(out_buf)
    safe = ctx["candidate_name_raw"].replace(" ", "_").replace("/", "_")
    return (f"{meta['output_prefix']}_{safe}.pdf", out_buf.getvalue(), "application/pdf")


def generate_statutory_document_pdf(
    candidate,
    doc_type,
    annexure=None,
    reconfirmed_joining_date=None,
    branch_address=None,
    extra_data=None,
    for_esign=True,
    use_kyc_ocr=True,
):
    """
    Unified dispatcher generating any Statutory Document PDF directly from code
    and the Statutory Documents/ folder for preview or direct Zoho Sign dispatch.
    """
    code = (doc_type or "").strip().upper()
    if code == "SA":
        return generate_service_agreement_pdf(
            candidate,
            annexure=annexure,
            reconfirmed_joining_date=reconfirmed_joining_date,
            branch_address=branch_address,
            extra_data=extra_data,
            for_esign=for_esign,
            use_kyc_ocr=use_kyc_ocr,
        )
    if code == "NDA":
        return generate_nda_pdf(
            candidate,
            reconfirmed_joining_date=reconfirmed_joining_date,
            branch_address=branch_address,
            extra_data=extra_data,
            for_esign=for_esign,
            use_kyc_ocr=use_kyc_ocr,
        )
    if code == "BOND":
        return generate_bond_pdf(
            candidate,
            reconfirmed_joining_date=reconfirmed_joining_date,
            branch_address=branch_address,
            extra_data=extra_data,
            for_esign=for_esign,
            use_kyc_ocr=use_kyc_ocr,
        )
    if code in STATUTORY_PDF_SOURCE_FILES:
        return generate_statutory_policy_ack_pdf(
            candidate,
            doc_type=code,
            reconfirmed_joining_date=reconfirmed_joining_date,
            branch_address=branch_address,
            extra_data=extra_data,
            for_esign=for_esign,
        )
    raise ValueError(f"'{doc_type}' is not a supported direct statutory document type.")



