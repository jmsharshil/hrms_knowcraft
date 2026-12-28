import logging
from datetime import datetime
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from .sender import send_email, send_text, send_document
from accounts.models import User
from .templates import NOTIFY_INTERNAL_HTML_TEMPLATES

logger = logging.getLogger(__name__)


def _get_candidate_documents(candidate):
    """Safely fetch candidate.documents (OneToOneField) without raising DoesNotExist."""
    try:
        return getattr(candidate, "documents", None)
    except ObjectDoesNotExist:
        return None


def _resolve_annexure_document_url(candidate, annexure):
    """
    Ensure the Salary Annexure PDF exists on candidate.documents and return (url, filename).
    Returns (None, None) if unavailable.
    """
    docs = _get_candidate_documents(candidate)
    if not docs or not getattr(docs, "salary_annexure", None):
        try:
            from .zoho_sign import send_salary_annexure_v2_zoho
            send_salary_annexure_v2_zoho(candidate, annexure)
            if hasattr(candidate, "refresh_from_db"):
                candidate.refresh_from_db()
            docs = _get_candidate_documents(candidate)
        except Exception as exc:
            logger.warning("Could not auto-generate salary annexure PDF for WhatsApp: %s", exc)
    if not docs or not getattr(docs, "salary_annexure", None):
        return None, None
    sa_field = docs.salary_annexure
    try:
        url = sa_field.url or ""
    except Exception:
        return None, None
    if not url:
        return None, None
    if not url.startswith(("http://", "https://")):
        base = (getattr(settings, "BACKEND_URL", None) or "").rstrip("/")
        if base:
            url = f"{base}/{url.lstrip('/')}"
        else:
            return None, None
    raw_name = (getattr(sa_field, "name", None) or "").split("/")[-1].strip()
    safe_cand = (getattr(candidate, "candidate_name", None) or "Candidate").strip().replace(" ", "_")
    filename = raw_name or f"{safe_cand}_Salary_Annexure.pdf"
    return url, filename


def format_annexure_date(date_value):
    """Format date to readable format (not ISO)."""
    if not date_value:
        return "-"
    if isinstance(date_value, str):
        try:
            # Handle ISO strings
            if 'T' in date_value or 'Z' in date_value:
                cleaned = date_value.replace('Z', '+00:00').split('+')[0].split('.')[0]
                date_value = datetime.fromisoformat(cleaned)
            else:
                date_value = datetime.fromisoformat(date_value)
        except ValueError:
            return date_value
    try:
        if hasattr(date_value, 'strftime'):
            return date_value.strftime("%d %b %Y")
        return str(date_value)
    except:
        return str(date_value)

def send_salary_annexure_email(annexure, requested_by):
    """
    Send full salary annexure details to HR Manager
    """

    candidate = annexure.job_application
    mrf = candidate.job.mrf
    approvers = list(User.objects.filter(role='hr_manager', is_active=True))
    assigned_hr = getattr(candidate.job, "assigned_to_internal_hr", None)
    if assigned_hr:
        approvers.append(assigned_hr)
    if hasattr(candidate.job, "assigned_internal_hrs"):
        approvers.extend(candidate.job.assigned_internal_hrs.all())
    approvers = list({user.pk: user for user in approvers}.values())
    if not approvers and not candidate.job.is_private:
        logger.error(
            "No HR approvers found for salary annexure for candidate %s",
            candidate.pk,
        )

    # =========================
    # HTML Template
    # =========================

    def build_html_content(approver):
        # Format dates and numbers for readability (non-ISO, Indian number formatting)
        formatted_effective_from = format_annexure_date(getattr(annexure, "effective_from", None))
        formatted_created_at = format_annexure_date(getattr(annexure, "created_at", None))
        formatted_updated_at = format_annexure_date(getattr(annexure, "updated_at", None))

        def fmt_num(val):
            if val is None:
                return "-"
            try:
                return f"{float(val):,.0f}"
            except (ValueError, TypeError):
                return str(val)

        return f"""
    <html>
    <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:Arial,Helvetica,sans-serif;">
        <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width:680px;margin:0 auto;background-color:#f4f4f7;">
            <tr>
                <td align="center" style="padding:30px 15px;">
                    <table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color:#ffffff;border:1px solid #e0e3e9;border-radius:12px;overflow:hidden;box-shadow:0 4px 12px rgba(0,0,0,0.06);">
                        <!-- Logo -->
                        <tr>
                            <td align="center" style="padding:40px 30px 25px 30px;background:#ffffff;">
                                <img src="https://hireprostorage.blob.core.windows.net/media/knowcraft_logo.png" alt="Knowcraft Analytics" style="max-width:280px;height:auto;display:block;margin:0 auto;">
                            </td>
                        </tr>
                        <!-- Separator -->
                        <tr><td style="padding:0 40px;"><hr style="border:0;border-top:1px solid #f0f2f7;margin:0;"></td></tr>
                        
                        <!-- Content -->
                        <tr>
                            <td style="padding:35px 40px 45px 40px;color:#333333;font-size:16px;line-height:1.6;">
                                <h2 style="margin:0 0 24px 0;color:#1f2937;font-size:26px;font-weight:600;">Salary Annexure Approval Required</h2>
                                
                                <p style="margin:0 0 18px 0;">Dear <strong>{approver.name}</strong>,</p>
                                
                                <p style="margin:0 0 24px 0;">
                                    Please review the salary annexure for candidate <strong>{candidate.candidate_name}</strong>.
                                </p>
                                
                                <!-- Candidate & Annexure Details -->
                                <h3 style="margin:28px 0 12px 0;color:#1f2937;font-size:18px;font-weight:600;">Candidate & Annexure Details</h3>
                                <table border="1" cellpadding="10" cellspacing="0" width="100%" style="border-collapse:collapse;border-color:#e2e8f0;font-size:15px;">
                                    <tr style="background:#f8fafc;">
                                        <td style="width:38%;font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Candidate Name</td>
                                        <td style="border:1px solid #e2e8f0;">{candidate.candidate_name}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Designation</td>
                                        <td style="border:1px solid #e2e8f0;">{annexure.designation}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Effective From</td>
                                        <td style="border:1px solid #e2e8f0;">{formatted_effective_from}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Gross Monthly</td>
                                        <td style="border:1px solid #e2e8f0;font-weight:500;">₹{fmt_num(annexure.gross_monthly)}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Net Monthly</td>
                                        <td style="border:1px solid #e2e8f0;font-weight:500;">₹{fmt_num(annexure.net_monthly)}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">CTC Annual</td>
                                        <td style="border:1px solid #e2e8f0;font-weight:500;">₹{fmt_num(annexure.ctc_annual)}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Status</td>
                                        <td style="border:1px solid #e2e8f0;">{annexure.status}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Revision Count</td>
                                        <td style="border:1px solid #e2e8f0;">{annexure.revision_count}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Prepared By</td>
                                        <td style="border:1px solid #e2e8f0;">{annexure.prepared_by}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Reviewed By</td>
                                        <td style="border:1px solid #e2e8f0;">{annexure.reviewed_by or "-"}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Created At</td>
                                        <td style="border:1px solid #e2e8f0;">{formatted_created_at}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Updated At</td>
                                        <td style="border:1px solid #e2e8f0;">{formatted_updated_at}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Notes</td>
                                        <td style="border:1px solid #e2e8f0;">{annexure.notes or "-"}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Rejection Reason</td>
                                        <td style="border:1px solid #e2e8f0;">{annexure.rejection_reason or "-"}</td>
                                    </tr>
                                </table>
                                
                                <h3 style="margin:32px 0 12px 0;color:#1f2937;font-size:18px;font-weight:600;">Monthly Earnings / Allowances</h3>
                                <table border="1" cellpadding="10" cellspacing="0" width="100%" style="border-collapse:collapse;border-color:#e2e8f0;font-size:15px;">
                                    <tr style="background:#f8fafc;">
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Basic + DA</td>
                                        <td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.basic_da)}</td>
                                    </tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Basket Allowances</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.basket_allowances)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">HRA</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.hra)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Medical Allowance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.medical_allowance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Leave Travel Allowance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.leave_travel_allowance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Telephone / Internet</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.telephone_internet_allowance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Books & Periodicals</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.books_periodicals)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Uniform Allowance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.uniform_allowance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Driver Salary</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.driver_salary)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Car Maintenance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.car_maintenance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Meals Allowance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.meals_allowance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Special Allowance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.special_allowance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Children Education Allowance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.children_education_allowance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Conveyance Allowance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.conveyance_allowance)}</td></tr>
                                </table>
                                
                                <h3 style="margin:32px 0 12px 0;color:#1f2937;font-size:18px;font-weight:600;">Employer Contributions</h3>
                                <table border="1" cellpadding="10" cellspacing="0" width="100%" style="border-collapse:collapse;border-color:#e2e8f0;font-size:15px;">
                                    <tr><td style="border:1px solid #e2e8f0;">Employer PF</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employer_pf)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Employer Insurance</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employer_insurance)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Employer Variable</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employer_variable_component)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Employer Gratuity</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employer_gratuity)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Employer ESIC</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employer_esic)}</td></tr>
                                    <tr style="background:#f0fdf4;">
                                        <td style="font-weight:700;color:#166534;border:1px solid #e2e8f0;">Total Employer Cost</td>
                                        <td style="text-align:right;font-weight:700;color:#166534;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employer_total)}</td>
                                    </tr>
                                </table>
                                
                                <h3 style="margin:32px 0 12px 0;color:#1f2937;font-size:18px;font-weight:600;">Employee Deductions</h3>
                                <table border="1" cellpadding="10" cellspacing="0" width="100%" style="border-collapse:collapse;border-color:#e2e8f0;font-size:15px;">
                                    <tr><td style="border:1px solid #e2e8f0;">Employee PF</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employee_pf)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Professional Tax</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employee_pt)}</td></tr>
                                    <tr><td style="border:1px solid #e2e8f0;">Employee ESIC</td><td style="text-align:right;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employee_esic)}</td></tr>
                                    <tr style="background:#fef2f2;">
                                        <td style="font-weight:700;color:#991b1b;border:1px solid #e2e8f0;">Total Deductions</td>
                                        <td style="text-align:right;font-weight:700;color:#991b1b;border:1px solid #e2e8f0;">₹{fmt_num(annexure.employee_total)}</td>
                                    </tr>
                                </table>
                                
                                <p style="margin:32px 0 8px 0;font-size:16px;">
                                    Kindly review and approve / reject the annexure at the earliest.
                                </p>
                                
                                <br>
                                <p style="margin:20px 0 6px 0;color:#555555;">Regards,</p>
                                <p style="margin:0;font-weight:700;color:#1f2937;">{requested_by.name}</p>
                                <p style="margin:4px 0 0 0;color:#555555;font-weight:700;">Recruitment Team<br>Knowcraft Analytics Private Limited.</p>
                            </td>
                        </tr>
                        
                        <!-- Footer -->
                        <tr>
                            <td style="background:#f8fafc;padding:18px 40px;text-align:center;font-size:13px;color:#64748b;border-top:1px solid #e2e8f0;">
                                © 2026 Knowcraft Analytics Private Limited • Confidential
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
        """

    # =========================
    # SEND EMAIL
    # =========================

    is_private = candidate.job.is_private

    if not is_private:
        def build_whatsapp_text(approver):
            return f"""
*Salary Annexure Approval Required*

Dear {approver.name},

Please review the salary annexure for the below candidate.

━━━━━━━━━━━━━━━━━━
*Candidate & Annexure Details*
━━━━━━━━━━━━━━━━━━
Candidate Name: {candidate.candidate_name}
Designation: {annexure.designation}
Effective From: {annexure.effective_from}
Gross Monthly: {annexure.gross_monthly}
Net Monthly: {annexure.net_monthly}
CTC Annual: {annexure.ctc_annual}
Status: {annexure.status}
Revision Count: {annexure.revision_count}
Prepared By: {annexure.prepared_by}
Reviewed By: {annexure.reviewed_by or "-"}
Created At: {annexure.created_at}
Updated At: {annexure.updated_at}
Notes: {annexure.notes or "-"}
Rejection Reason: {annexure.rejection_reason or "-"}

━━━━━━━━━━━━━━━━━━
*Monthly Earnings / Allowances*
━━━━━━━━━━━━━━━━━━
Basic + DA: {annexure.basic_da}
Basket Allowances: {annexure.basket_allowances}
HRA: {annexure.hra}
Medical Allowance: {annexure.medical_allowance}
Leave Travel Allowance: {annexure.leave_travel_allowance}
Telephone / Internet: {annexure.telephone_internet_allowance}
Books & Periodicals: {annexure.books_periodicals}
Uniform Allowance: {annexure.uniform_allowance}
Driver Salary: {annexure.driver_salary}
Car Maintenance: {annexure.car_maintenance}
Meals Allowance: {annexure.meals_allowance}
Special Allowance: {annexure.special_allowance}
Children Education Allowance: {annexure.children_education_allowance}
Conveyance Allowance: {annexure.conveyance_allowance}

━━━━━━━━━━━━━━━━━━
*Employer Contributions*
━━━━━━━━━━━━━━━━━━
Employer PF: {annexure.employer_pf}
Employer Insurance: {annexure.employer_insurance}
Employer Variable: {annexure.employer_variable_component}
Employer Gratuity: {annexure.employer_gratuity}
Employer ESIC: {annexure.employer_esic}
Total Employer Cost: {annexure.employer_total}

━━━━━━━━━━━━━━━━━━
*Employee Deductions*
━━━━━━━━━━━━━━━━━━
Employee PF: {annexure.employee_pf}
Professional Tax: {annexure.employee_pt}
Employee ESIC: {annexure.employee_esic}
Total Deductions: {annexure.employee_total}

━━━━━━━━━━━━━━━━━━

Kindly review and approve / reject the annexure at the earliest.

Regards,
{requested_by.name}
Recruitment Team
Knowcraft Analytics Private Limited
            """
        annexure_attachment = None
        docs = _get_candidate_documents(candidate)
        if not docs or not getattr(docs, "salary_annexure", None):
            try:
                from .zoho_sign import send_salary_annexure_v2_zoho
                send_salary_annexure_v2_zoho(candidate, annexure)
                if hasattr(candidate, "refresh_from_db"):
                    candidate.refresh_from_db()
                docs = _get_candidate_documents(candidate)
            except Exception as exc:
                logger.warning("Could not auto-generate salary annexure PDF before email: %s", exc)
        if docs:
            from .annexure_attachment import get_annexure_attachment
            annexure_attachment = get_annexure_attachment(docs)
        annexure_doc_url, annexure_doc_filename = _resolve_annexure_document_url(candidate, annexure)

        # Send a single approval email: main receiver is an approver other than the creator,
        # and all remaining approvers are placed in CC.
        creator_emails = set()
        for user_obj in (getattr(annexure, "prepared_by", None), requested_by):
            u_email = (getattr(user_obj, "email", None) or "").strip().lower()
            if u_email:
                creator_emails.add(u_email)

        email_approvers = [a for a in approvers if getattr(a, "email", None) and a.email.strip()]
        if email_approvers:
            non_creator = [a for a in email_approvers if a.email.strip().lower() not in creator_emails]
            primary_approver = non_creator[0] if non_creator else email_approvers[0]
            primary_email = primary_approver.email.strip()
            cc_emails = []
            seen = {primary_email.lower()}
            for a in email_approvers:
                addr = a.email.strip()
                if addr.lower() not in seen:
                    seen.add(addr.lower())
                    cc_emails.append(addr)

            personalized_html = build_html_content(primary_approver)
            send_email(
                subject=f"Salary Annexure Approval - {candidate.candidate_name}",
                text="Please view this email in HTML format.",
                to=primary_email,
                cc=cc_emails,
                template=personalized_html,
                attachments=[annexure_attachment] if annexure_attachment else None,
                event="salary_annexure_approval",
                email_type="internal",
                candidate=candidate,
            )

        for approver in approvers:
            if approver.phone:
                send_text(to=approver.phone, text=build_whatsapp_text(approver), candidate=candidate, event="salary_annexure_approval")
                if annexure_doc_url:
                    send_document(
                        to=approver.phone,
                        file_url=annexure_doc_url,
                        filename=annexure_doc_filename,
                        text=f"Salary Annexure - {candidate.candidate_name}",
                        candidate=candidate,
                        event="salary_annexure_approval",
                    )
    else:
        print(f"Skipping Salary Annexure notification for private job: {candidate.job.id}")


def build_candidate_annexure_portal_url(token):
    """Build the frontend URL for the candidate Salary Annexure review portal."""
    from django.conf import settings

    base = (getattr(settings, "FRONTEND_URL", None) or "http://localhost:5173").strip().rstrip("/")
    return f"{base}/annexure-review/{token}/"


def send_candidate_annexure_portal_email(annexure, portal_url, requested_by=None):
    """Email the candidate a secure link to review, approve, or reject their Salary Annexure."""
    import html as html_lib
    from .notifications import resolve_candidate_outbound_email

    candidate = annexure.job_application
    recipient = resolve_candidate_outbound_email(candidate)
    if not recipient:
        logger.warning("Cannot send candidate annexure portal email: missing candidate_email for %s", candidate.pk)
        return False

    cand_name = html_lib.escape(str(getattr(candidate, "candidate_name", None) or "Candidate"))
    desig = html_lib.escape(str(getattr(annexure, "designation", None) or "Associate"))
    dept = html_lib.escape(str(getattr(annexure, "department", None) or ""))
    role_line = f"{desig} ({dept})" if dept else desig
    version = (getattr(annexure, "revision_count", 0) or 0) + 1
    safe_url = html_lib.escape(portal_url, quote=True)

    html_body = f"""
    <html>
    <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:Arial,Helvetica,sans-serif;">
        <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width:620px;margin:0 auto;background-color:#f4f4f7;">
            <tr>
                <td style="padding:28px 16px;">
                    <table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color:#ffffff;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden;">
                        <tr>
                            <td style="background:#163B63;padding:24px 32px;color:#ffffff;">
                                <h2 style="margin:0;font-size:20px;font-weight:700;">Salary Annexure for Your Review (v{version})</h2>
                            </td>
                        </tr>
                        <tr>
                            <td style="padding:28px 32px;color:#1f2937;font-size:15px;line-height:1.6;">
                                <p style="margin:0 0 14px 0;">Dear <strong>{cand_name}</strong>,</p>
                                <p style="margin:0 0 16px 0;">
                                    Your Salary Annexure for the role of <strong>{role_line}</strong> is ready for review.
                                </p>
                                <table border="0" cellpadding="8" cellspacing="0" width="100%" style="background:#f8fafc;border:1px solid #e2e8f0;margin-bottom:20px;font-size:14px;">
                                    <tr><td><strong>Annual CTC:</strong></td><td>Rs. {int(round(float(annexure.ctc_annual or 0))):,}</td></tr>
                                    <tr><td><strong>Gross Monthly:</strong></td><td>Rs. {int(round(float(annexure.gross_monthly or 0))):,}</td></tr>
                                    <tr><td><strong>Net Monthly:</strong></td><td>Rs. {int(round(float(annexure.net_monthly or 0))):,}</td></tr>
                                </table>
                                <p style="margin:0 0 22px 0;text-align:center;">
                                    <a href="{safe_url}" style="display:inline-block;background:#163B63;color:#ffffff;text-decoration:none;font-weight:700;padding:12px 24px;border-radius:6px;">
                                        Review &amp; Respond to Salary Annexure
                                    </a>
                                </p>
                                <p style="margin:0 0 14px 0;font-size:13px;color:#475569;">
                                    If the button does not open, copy this link into your browser:<br>
                                    <a href="{safe_url}">{safe_url}</a>
                                </p>
                                <p style="margin:18px 0 0 0;color:#475569;">Regards,<br><strong>Team HR &ndash; Knowcraft Analytics</strong></p>
                            </td>
                        </tr>
                    </table>
                </td>
            </tr>
        </table>
    </body>
    </html>
    """
    text_body = (
        f"Dear {getattr(candidate, 'candidate_name', 'Candidate')},\n\n"
        f"Please review your Salary Annexure (v{version}) for {getattr(annexure, 'designation', '')}:\n"
        f"{portal_url}\n\nRegards,\nKnowcraft Analytics HR"
    )
    annexure_attachment = None
    docs = _get_candidate_documents(candidate)
    if docs:
        from .annexure_attachment import get_annexure_attachment
        annexure_attachment = get_annexure_attachment(docs)

    send_email(
        subject=f"Action Required: Review Your Salary Annexure (v{version}) - Knowcraft Analytics",
        text=text_body,
        to=recipient,
        template=html_body,
        attachments=[annexure_attachment] if annexure_attachment else None,
        event="candidate_annexure_portal",
        email_type="candidate",
        candidate=candidate,
    )

    candidate_phone = (getattr(candidate, "candidate_phone", None) or "").strip()
    is_private = bool(getattr(getattr(candidate, "job", None), "is_private", False))
    if candidate_phone and not is_private:
        role_display = f"{getattr(annexure, 'designation', 'Associate')}"
        dept_raw = (getattr(annexure, "department", None) or "").strip()
        if dept_raw:
            role_display = f"{role_display} ({dept_raw})"
        whatsapp_text = (
            f"Dear {getattr(candidate, 'candidate_name', 'Candidate')},\n\n"
            f"Your *Salary Annexure (v{version})* for the role of *{role_display}* is ready for your review.\n\n"
            f"Annual CTC: Rs. {int(round(float(annexure.ctc_annual or 0))):,}\n"
            f"Gross Monthly: Rs. {int(round(float(annexure.gross_monthly or 0))):,}\n"
            f"Net Monthly: Rs. {int(round(float(annexure.net_monthly or 0))):,}\n\n"
            f"Please review and approve / reject using this link:\n{portal_url}\n\n"
            f"Regards,\nTeam HR – Knowcraft Analytics"
        )
        send_text(
            to=candidate_phone,
            text=whatsapp_text,
            candidate=candidate,
            event="candidate_annexure_portal",
        )
        annexure_doc_url, annexure_doc_filename = _resolve_annexure_document_url(candidate, annexure)
        if annexure_doc_url:
            send_document(
                to=candidate_phone,
                file_url=annexure_doc_url,
                filename=annexure_doc_filename,
                text=f"Salary Annexure (v{version}) - {getattr(candidate, 'candidate_name', 'Candidate')}",
                candidate=candidate,
                event="candidate_annexure_portal",
            )
    return True


def send_hr_annexure_decision_email(annexure, decision, reason=""):
    """Notify ONLY the person who generated the annexure when a candidate approves or rejects it.
    Uses formatted dates (non-ISO) and new templates. Only sends to prepared_by (the generator)."""
    import html as html_lib
    from .templates import NOTIFY_INTERNAL_HTML_TEMPLATES

    candidate = annexure.job_application

    # ONLY send to who generated the annexure (prepared_by)
    prepared_by = getattr(annexure, "prepared_by", None)
    if not prepared_by or not getattr(prepared_by, "email", None):
        logger.warning("No prepared_by email for annexure %s. Skipping decision notification.", annexure.id)
        return []

    unique_recipients = [prepared_by.email.strip()]

    is_approved = str(decision).lower() in ("approve", "approved")
    status_word = "approved" if is_approved else "rejected"
    template_key = f"annexure_{status_word}"
    version = (getattr(annexure, "revision_count", 0) or 0) + 1

    # Format dates (non-ISO)
    formatted_effective_from = format_annexure_date(getattr(annexure, "effective_from", None))

    ctc_annual = getattr(annexure, "ctc_annual", None)
    if ctc_annual is not None and str(ctc_annual).strip() != "":
        try:
            ctc_annual = f"{int(round(float(ctc_annual))):,}"
        except (ValueError, TypeError):
            ctc_annual = str(ctc_annual)
    else:
        ctc_annual = "-"

    prepared_by_name = (
        (getattr(prepared_by, "name", None) or "").strip()
        or (getattr(prepared_by, "username", None) or "").strip()
        or "HR"
    )

    template_context = {
        "candidate": candidate,
        "candidate_name": getattr(candidate, "candidate_name", "Candidate") or "Candidate",
        "candidate_id": getattr(candidate, "id", ""),
        "prepared_by": prepared_by_name,
        "version": version,
        "formatted_effective_from": formatted_effective_from,
        "annexure_ctc_annual": ctc_annual,
        "rejection_reason": (reason or "").strip() or "No reason provided",
        "FRONTEND_URL": getattr(settings, "FRONTEND_URL", "https://hrms.knowcraft.in"),
    }

    html_template = NOTIFY_INTERNAL_HTML_TEMPLATES.get(
        template_key,
        f"<p>Candidate has {status_word} the annexure. Reason: {reason}</p>"
    )
    subject = f"Annexure {status_word.title()} by Candidate - {getattr(candidate, 'candidate_name', 'Candidate')} (v{version})"
    for email_addr in unique_recipients:
        try:
            rendered_html = html_template.format(**template_context)
        except Exception as fmt_err:
            logger.warning("Template formatting error for annexure %s: %s. Falling back to plain text.", annexure.id, fmt_err)
            rendered_html = html_template

        send_email(
            subject=subject,
            text=f"Annexure {status_word} by candidate. Reason: {reason or '-'}",
            to=email_addr,
            template=rendered_html,
            event=f"annexure_{status_word}",
            email_type="internal",
            candidate=candidate,
        )

    logger.info("Annexure %s notification sent ONLY to generator (%s)", status_word, prepared_by)
    return unique_recipients


def send_preparer_hr_decision_notification(annexure, decision, reviewed_by=None, reason=""):
    """Send a simple email and WhatsApp text to the annexure preparer when HR approves or rejects it."""
    prepared_by = getattr(annexure, "prepared_by", None)
    if not prepared_by:
        logger.warning("No prepared_by user for annexure %s. Skipping HR decision notification.", annexure.id)
        return

    candidate = annexure.job_application
    candidate_name = getattr(candidate, "candidate_name", "Candidate") or "Candidate"
    is_approved = str(decision).lower() in ("approve", "approved")
    status_word = "Approved" if is_approved else "Rejected"
    reviewer_name = (
        (getattr(reviewed_by, "name", None) or "").strip()
        or (getattr(reviewed_by, "username", None) or "").strip()
        or "HR"
    )
    preparer_name = (
        (getattr(prepared_by, "name", None) or "").strip()
        or (getattr(prepared_by, "username", None) or "").strip()
        or "Team"
    )
    clean_reason = (reason or "").strip()

    subject = f"Salary Annexure {status_word} by HR - {candidate_name}"
    if is_approved:
        text_body = (
            f"Hi {preparer_name},\n\n"
            f"The salary annexure for {candidate_name} has been approved by {reviewer_name}.\n\n"
            f"Regards,\nKnowcraft HRMS"
        )
        html_body = (
            f"<p>Hi {preparer_name},</p>"
            f"<p>The salary annexure for <strong>{candidate_name}</strong> has been "
            f"<strong>approved</strong> by {reviewer_name}.</p>"
            f"<p>Regards,<br>Knowcraft HRMS</p>"
        )
        wa_text = (
            f"Hi {preparer_name}, the salary annexure for {candidate_name} "
            f"has been approved by {reviewer_name}."
        )
    else:
        reason_line = clean_reason or "No reason provided"
        text_body = (
            f"Hi {preparer_name},\n\n"
            f"The salary annexure for {candidate_name} has been rejected by {reviewer_name}.\n"
            f"Reason: {reason_line}\n\n"
            f"Regards,\nKnowcraft HRMS"
        )
        html_body = (
            f"<p>Hi {preparer_name},</p>"
            f"<p>The salary annexure for <strong>{candidate_name}</strong> has been "
            f"<strong>rejected</strong> by {reviewer_name}.</p>"
            f"<p><strong>Reason:</strong> {reason_line}</p>"
            f"<p>Regards,<br>Knowcraft HRMS</p>"
        )
        wa_text = (
            f"Hi {preparer_name}, the salary annexure for {candidate_name} "
            f"has been rejected by {reviewer_name}.\nReason: {reason_line}"
        )

    preparer_email = (getattr(prepared_by, "email", None) or "").strip()
    if preparer_email:
        send_email(
            subject=subject,
            text=text_body,
            to=preparer_email,
            template=html_body,
            event=f"annexure_hr_{status_word.lower()}",
            email_type="internal",
            candidate=candidate,
        )

    preparer_phone = (getattr(prepared_by, "phone", None) or "").strip()
    if preparer_phone:
        send_text(
            to=preparer_phone,
            text=wa_text,
            candidate=candidate,
            event=f"annexure_hr_{status_word.lower()}",
        )

