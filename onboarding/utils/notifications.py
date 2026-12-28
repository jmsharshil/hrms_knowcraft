# notifications.py
import logging
import re
from typing import Optional, Dict, Any
from django.core.exceptions import ObjectDoesNotExist
from .pdf_maker import generate_offer_letter
from .sender import send_email, send_text
from .templates import HTML_TEMPLATES
from .opensign import send_to_opensign_and_get_link
from accounts.models import User
logger = logging.getLogger(__name__)
from django.conf import settings

FRONTEND_URL = getattr(settings,"FRONTEND_URL")


def resolve_candidate_outbound_email(candidate: Any) -> str:
    """
    Outbound email routing rule:
    - Before Date of Joining (days_until_joining > 0): always personal / candidate_email
    - On Day 0 or after (days_until_joining <= 0): work_email only (if present)

    Returns empty string when no suitable address is available.
    """
    personal = (getattr(candidate, "candidate_email", None) or "")
    try:
        form = getattr(candidate, "onboarding_form", None)
        if form is not None:
            personal = personal or (getattr(form, "personal_email_id", None) or "")
    except ObjectDoesNotExist:
        pass
    personal = (personal or "").strip()

    work = (getattr(candidate, "work_email", None) or "").strip()

    joining_date = getattr(candidate, "joining_date", None)
    if joining_date:
        try:
            from django.utils import timezone
            today = timezone.now().date()
            days_until = (joining_date - today).days
        except Exception:
            days_until = 1
    else:
        days_until = 1

    if days_until <= 0:
        return work
    return personal


def format_notification_text(template_str: str, **kwargs) -> str:
    """
    Safely format SMS/WhatsApp messages, gracefully resolving nested attributes
    (e.g., candidate.job.department.name) without raising AttributeError if any
    intermediate relationship is None.
    """
    if not template_str:
        return ""
    try:
        return template_str.format(**kwargs)
    except Exception:
        class _SafeWrapper:
            def __init__(self, target):
                self._target = target
            def __getattr__(self, name):
                if self._target is None:
                    return _SafeWrapper(None)
                val = getattr(self._target, name, None)
                if val is None or not isinstance(val, (str, int, float, bool)):
                    return _SafeWrapper(val)
                return val
            def __str__(self):
                return str(self._target) if self._target is not None else ""
        safe_kwargs = {k: _SafeWrapper(v) if not isinstance(v, (str, int, float, bool)) else v for k, v in kwargs.items()}
        try:
            return template_str.format(**safe_kwargs)
        except Exception:
            return template_str

# ----------------------------------------------------------------------
# Mapping: stage → notification configuration
# ----------------------------------------------------------------------

_NOTIFICATION_MAP: dict[str, dict[str, Any]] = {

    # --------------------------------------------------------------
    # 0. APPLICATION / DUPLICATE CHECK
    # --------------------------------------------------------------
    "received": {
        "email": {
            "subject": "Application Received - Thank You",
            "text": "Thank you for applying to Knowcraft Analytics. Your application has been successfully received and is now under review by our HR team.",
        },
        "sms": "Thank you for applying to Knowcraft Analytics. Your application has been received and is under review.",
        "log": "Application acknowledgment sent to {candidate.candidate_email}",
    },
    "duplicate_rejected": {
        "email": {
            "subject": "Duplicate Application Notification",
            "text": "Thank you for your interest in Knowcraft Analytics. We have already received a recent application from you. As per our duplicate application policy, this submission cannot be processed further.",
        },
        "sms": """Dear {candidate.candidate_name},

Thank you for your interest in opportunities with Knowcraft Analytics.

Our records indicate that a recent application has already been received from you. As per our duplicate application policy, we are unable to process this submission further at this time.

You are welcome to apply again after a reasonable period.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Duplicate rejection sent to {candidate.candidate_email}",
    },

    # --------------------------------------------------------------
    # 1. SHORTLIST + INTERVIEW FLOW
    # --------------------------------------------------------------
    "shortlisted": {
        "email": {
            "subject": "You Have Been Shortlisted",
            "text": "We are pleased to inform you that your profile has been shortlisted for the next stage of our selection process.",
        },
        "sms": "Congratulations! Your profile has been shortlisted for the next stage at Knowcraft Analytics.",
        "log": "Shortlisting notification sent to {candidate.candidate_email}",
        "schedule_link": True
    },
    "interview_pending_1": {
        "email": {
            "subject": "HR Interview Scheduled",
            "text": "Your HR interview has been scheduled. Please check your email for complete details and joining link.",
        },
        "sms": "Your HR interview has been scheduled. Please check your email for date, time and joining link.",
        "log": "Interview pending notification sent to {candidate.candidate_email}",
    },
    "interview_done_1": {
        "email": {
            "subject": "Thank You for Attending the HR Interview",
            "text": "Thank you for taking the time to attend the HR interview. Our team is currently reviewing all candidates.",
        },
        "sms": "Thank you for attending the HR interview. We will update you shortly on the next steps.",
        "log": "Interview completion message sent to {candidate.candidate_email}",
    },
    "interview_rejected_1": {
        "email": {
            "subject": "HR Interview Outcome",
            "text": "Thank you for your participation in the HR interview. After careful consideration, we will not be moving forward with your application at this time.",
        },
        "sms": """Dear {candidate.candidate_name},

Greetings from Knowcraft Analytics.

Thank you for taking the time to participate in the HR round of our interview process.

After careful consideration, we regret to inform you that we will not be proceeding with your application further at this stage. While we were impressed with your profile, the decision was based on current requirements.

We sincerely appreciate your interest and wish you every success in your future endeavors.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Interview round 1 rejection sent to {candidate.candidate_email}",
    },
    "interview_next_2": {
        "email": {
            "subject": "Technical Round Scheduled",
            "text": "You have successfully cleared the HR round and have been shortlisted for the Technical Round.",
        },
        "sms": "You have cleared the HR round and are now shortlisted for the Technical Round.",
        "log": "Round 2 notification sent to {candidate.candidate_email}",
        "schedule_link": True
    },
    "interview_pending_2": {
        "email": {
            "subject": "Technical Interview Scheduled",
            "text": "Your Technical interview has been scheduled. Please check your email for details and joining link.",
        },
        "sms": "Your Technical interview has been scheduled. Please check your email for date, time and link.",
        "log": "Interview round 2 pending notification sent to {candidate.candidate_email}",
    },
    "interview_done_2": {
        "email": {
            "subject": "Thank You for Attending the Technical Interview",
            "text": "Thank you for attending the Technical interview. Our panel is currently evaluating the results.",
        },
        "sms": "Thank you for attending the Technical interview. We will update you soon.",
        "log": "Interview round 2 completion message sent to {candidate.candidate_email}",
    },
    "interview_rejected_2": {
        "email": {
            "subject": "Technical Round Outcome",
            "text": "Thank you for your time and effort in the Technical round. We will not be proceeding further with your application at this stage.",
        },
        "sms": """Dear {candidate.candidate_name},

Greetings from Knowcraft Analytics.

Thank you for participating in the Technical Round of our interview process.

Following a thorough evaluation, we regret to inform you that we will not be moving forward with your application. We truly value the time and effort you invested.

We encourage you to explore future opportunities with us and wish you continued success in your career.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Interview rejection for round 2 sent to {candidate.candidate_email}",
    },
    "interview_next_3": {
        "email": {
            "subject": "Case Study Round Scheduled",
            "text": "You have successfully cleared the Technical round and have been shortlisted for the Case Study Round.",
        },
        "sms": "You have cleared the Technical round and are now shortlisted for the Case Study Round.",
        "log": "Round 3 notification sent to {candidate.candidate_email}",
        "schedule_link": True
    },
    "interview_pending_3": {
        "email": {
            "subject": "Case Study Round Scheduled",
            "text": "Your Case Study round has been scheduled. Please check your email for complete details.",
        },
        "sms": "Your Case Study round has been scheduled. Please check your email for details.",
        "log": "Interview round 3 pending notification sent to {candidate.candidate_email}",
    },
    "interview_done_3": {
        "email": {
            "subject": "Thank You for Attending the Case Study Round",
            "text": "Thank you for completing the Case Study round. Our team is now reviewing the submissions.",
        },
        "sms": "Thank you for completing the Case Study round. We will update you shortly.",
        "log": "Interview round 3 completion message sent to {candidate.candidate_email}",
    },
    "interview_rejected_3": {
        "email": {
            "subject": "Case Study Round Outcome",
            "text": """Dear {candidate.candidate_name},

Greetings from Knowcraft Analytics.

Thank you for participating in the Case Study Round of our interview process.

After careful consideration, we regret to inform you that we will not be proceeding further with your application. We sincerely appreciate your effort and interest in our organization.

We wish you the very best for your professional journey ahead.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        },
        "sms": "Thank you for the Case Study round. We will not be moving forward with your application.",
        "log": "Interview rejection for round 3 sent to {candidate.candidate_email}",
    },
    "interview_next_final": {
        "email": {
            "subject": "Final Round Scheduled",
            "text": "You have successfully cleared the Case Study round and have been shortlisted for the Final Round.",
        },
        "sms": "You have cleared the Case Study round and are now shortlisted for the Final Round.",
        "log": "Final Round selection notification sent to {candidate.candidate_email}",
        "schedule_link": True
    },
    "interview_pending_final": {
        "email": {
            "subject": "Final Interview Scheduled",
            "text": "Your Final interview has been scheduled. Please check your email for details and joining link.",
        },
        "sms": "Your Final interview has been scheduled. Please check your email for details.",
        "log": "Final Interview pending notification sent to {candidate.candidate_email}",
    },
    "interview_done_final": {
        "email": {
            "subject": "Thank You for Attending the Final Round",
            "text": "Thank you for attending the Final interview. The panel is now deliberating.",
        },
        "sms": "Thank you for attending the Final round. We will update you soon.",
        "log": "Final Interview completion message sent to {candidate.candidate_email}",
    },
    "interview_rejected_final": {
        "email": {
            "subject": "Final Round Outcome",
            "text": "Thank you for your time and effort throughout the final round. We will not be proceeding with your candidature at this stage.",
        },
        "sms": """Dear {candidate.candidate_name},

Greetings from Knowcraft Analytics.

Thank you for taking the time to participate in the Final Round of our selection process.

After comprehensive evaluation, we regret to inform you that we will not be moving forward with your application. This was a competitive process, and we appreciate your engagement throughout.

We wish you success in all your future endeavors.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Interview rejection for final round sent to {candidate.candidate_email}",
    },
    "interview_next_management_client": {
        "email": {
            "subject": "Management / Client Round Scheduled",
            "text": "You have successfully cleared the previous rounds and have been shortlisted for the Management / Client Round.",
        },
        "sms": "You have been shortlisted for the Management / Client Round.",
        "log": "Management Client Round notification sent to {candidate.candidate_email}",
        "schedule_link": True
    },
    "interview_pending_management_client": {
        "email": {
            "subject": "Management / Client Interview Scheduled",
            "text": "Your Management / Client interview has been scheduled. Please check your email for details.",
        },
        "sms": "Your Management / Client interview has been scheduled. Please check your email.",
        "log": "Interview management client round pending notification sent to {candidate.candidate_email}",
    },
    "interview_done_management_client": {
        "email": {
            "subject": "Thank You for Attending the Management / Client Round",
            "text": "Thank you for attending the Management / Client interview. The final decision is under review.",
        },
        "sms": "Thank you for attending the Management / Client round. We will update you shortly.",
        "log": "Interview management client round completion message sent to {candidate.candidate_email}",
    },
    "interview_rejected_management_client": {
        "email": {
            "subject": "Management / Client Round Outcome",
            "text": "Thank you for your participation in the Management / Client round. We regret to inform you that we will not be proceeding further.",
        },
        "sms": """Dear {candidate.candidate_name},

Greetings from Knowcraft Analytics.

Thank you for participating in the Management / Client Round of our interview process.

Following detailed discussions and evaluation, we regret to inform you that we will not be progressing further with your application. We greatly appreciate the time and effort you invested in meeting with our team.

We encourage you to stay connected for future opportunities and wish you continued success.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Interview rejection for management client round sent to {candidate.candidate_email}",
    },

    # --------------------------------------------------------------
    # 2. SELECTION & APPROVAL FLOW
    # --------------------------------------------------------------
    "selected": {
        "email": {
            "subject": "You Have Been Selected",
            "text": "Congratulations! You have been selected by the interview panel. Your profile is now with the approval committee.",
        },
        "sms": """Dear {candidate.candidate_name},
Congratulations! 🎉

We are pleased to inform you that you have been selected for the position of *{candidate.job.designation.name}* ({candidate.job.department.name}) at Knowcraft Analytics after successfully completing all interview rounds.

Our team was impressed with your skills and performance, and we look forward to having you onboard.

Our HR team will connect with you shortly to share the offer details and next steps.

Congratulations once again and welcome to Knowcraft Analytics!

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Selection notification sent to {candidate.candidate_email}",
    },
    "approval_pending": {
        "email": {
            "subject": "Profile Sent for Final Approval",
            "text": "Your profile has been forwarded for final approval. We will update you as soon as the decision is received.",
        },
        "sms": "Your profile has been sent for final approval. We will keep you posted.",
        "log": "Approval pending notification sent to {candidate.candidate_email}",
    },
    "approved": {
        "email": {
            "subject": "Profile Approved - Next Steps",
            "text": "Your profile has been officially approved. Our HR team will now prepare your offer letter.",
        },
        "sms": "Your profile has been approved for the position of *{candidate.job.designation.name}* ({candidate.job.department.name}). Offer letter preparation has started.",
        "log": "Approval confirmation sent to {candidate.candidate_email}",
    },
    "approval_rejected": {
        "email": {
            "subject": "Application Update",
            "text": "After careful review, the hiring manager has decided not to proceed with your profile at this time.",
        },
        "sms": "We regret to inform you that your profile was not approved at this stage.",
        "log": "Approval rejection sent to {candidate.candidate_email}",
    },

    # ---------------------------- SALARY & ANNEXURE FLOW ----------------------------
    "salary_docs_pending": {
        "email": {
            "subject": "Request to Upload Salary Documents",
            "text": "To proceed with your offer, please upload your latest salary slips and bank statements using the secure link provided.",
        },
        "sms": "Please upload your latest salary slips and bank statements using the link sent to your email.",
        "log": "Salary document upload request sent to {candidate.candidate_email}",
    },
    "salary_docs_uploaded": {
        "email": {
            "subject": "Salary Documents Received",
            "text": "Thank you. We have received your salary documents. Our HR team will review them shortly.",
        },
        "sms": "Salary documents received. HR will review them shortly.",
        "log": "Salary documents uploaded confirmation sent to {candidate.candidate_email}",
    },
    "hr_review_docs": {
        "email": {
            "subject": "Salary Documents Under Review",
            "text": "Your salary documents are currently being reviewed by HR.",
        },
        "sms": "Your salary documents are under HR review.",
        "log": "HR review of salary documents started for {candidate.candidate_email}",
    },
    "hr_review_ok": {
        "email": {
            "subject": "Salary Documents Verified Successfully",
            "text": "Your salary documents have been successfully verified. We are now preparing your salary annexure.",
        },
        "sms": "Salary documents verified. Salary annexure is being prepared.",
        "log": "HR verified salary documents for {candidate.candidate_email}",
    },
    "hr_review_rejected": {
        "email": {
            "subject": "Salary Documents Require Re-upload",
            "text": "Some of the uploaded salary documents were unclear or incomplete. Please re-upload the required files.",
        },
        "sms": "Some salary documents need re-upload. Please check your email for details.",
        "log": "HR rejected salary documents for {candidate.candidate_email}",
    },
    "salary_annexure_prep": {
        "email": {
            "subject": "Salary Annexure Under Preparation",
            "text": "We are preparing your salary annexure based on the verified documents.",
        },
        "sms": "Your salary annexure is being prepared.",
        "log": "Salary annexure preparation started for {candidate.candidate_email}",
    },
    "salary_annexure_review": {
        "email": {
            "subject": "Salary Annexure Sent for Approval",
            "text": "Your salary annexure has been forwarded to the HR Head for final approval.",
        },
        "sms": "Salary annexure sent for HR Head approval.",
        "log": "Salary annexure sent for approval for {candidate.candidate_email}",
    },
    "approved_annexure": {
        "email": {
            "subject": "Salary Annexure Approved",
            "text": "Your salary annexure has been approved. We will now prepare your formal offer letter.",
        },
        "sms": "Salary annexure approved. Offer letter preparation in progress.",
        "log": "Salary annexure approval sent to {candidate.candidate_email}",
    },
    "rejected_annexure": {
        "email": {
            "subject": "Salary Annexure Requires Revision",
            "text": "The HR Head has requested some changes to the salary annexure. We will update and resend it shortly.",
        },
        "sms": "Salary annexure requires revision. We will update you shortly.",
        "log": "Salary annexure rejected for {candidate.candidate_email}",
    },

    # --------------------------------------------------------------
    # 3. OFFER FLOW
    # --------------------------------------------------------------
    "offer_pending": {
        "email": {
            "subject": "Offer Letter Preparation in Progress",
            "text": "Your offer letter is currently being prepared by the HR team.",
        },
        "sms": "Your offer letter is being prepared.",
        "log": "Offer pending notification sent to {candidate.candidate_email}",
    },
    "offer_sent": {
        "email": {
            "subject": "Your Offer Letter - Signature Required",
            "text": "Please review and sign your offer letter using the secure link provided in this email.",
        },
        "sms": "Your offer letter is ready. Please check your email to review and sign.",
        "opensign": True,
        "log": "Offer letter sent for signing to {candidate.candidate_email}",
    },
    "offer_accepted": {
        "email": {
            "subject": "Offer Accepted - Next Steps",
            "text": "Thank you for accepting the offer. Please upload your resignation / relieving letter to proceed with onboarding.",
        },
        "sms": "Offer accepted. Please upload your resignation letter using the link sent to your email.",
        "log": "Offer acceptance notification sent to {candidate.candidate_email}",
    },
    "offer_rejected": {
        "email": {
            "subject": "Offer Declined",
            "text": "We note that you have declined the offer. Your application has been closed. Thank you for considering Knowcraft Analytics.",
        },
        "sms": "You have declined the offer. Your application is now closed.",
        "log": "Offer rejection notification sent to {candidate.candidate_email}",
    },

    # --------------------------------------------------------------
    # 4. RESIGNATION FLOW
    # --------------------------------------------------------------
    "resignation_pending": {
        "email": {
            "subject": "Request to Upload Resignation Letter",
            "text": "To proceed with your joining formalities, please upload your resignation / relieving letter within 48 hours using the secure link.",
        },
        "sms": "Please upload your resignation letter within 48 hours using the link sent to your email.",
        "log": "Resignation letter request sent to {candidate.candidate_email}",
    },
    "resignation_uploaded": {
        "email": {
            "subject": "Resignation Letter Received",
            "text": "Thank you. We have received your resignation letter. HR will verify it shortly.",
        },
        "sms": "Resignation letter received. HR will verify shortly.",
        "log": "Resignation uploaded confirmation sent to {candidate.candidate_email}",
    },
    "resignation_review": {
        "email": {
            "subject": "Resignation Letter Under Review",
            "text": "Your resignation letter is currently under review by HR.",
        },
        "sms": "Your resignation letter is under HR review.",
        "log": "Resignation review started for {candidate.candidate_email}",
    },
    "resignation_approved": {
        "email": {
            "subject": "Resignation Letter Approved",
            "text": "Your resignation letter has been approved. Please proceed with uploading the remaining joining documents.",
        },
        "sms": "Resignation letter approved. Please upload remaining documents.",
        "log": "Resignation approved notification sent to {candidate.candidate_email}",
    },
    "resignation_rejected": {
        "email": {
            "subject": "Resignation Letter Requires Re-upload",
            "text": "Your resignation letter was unclear or incomplete. Please re-upload a clear copy using the same link.",
        },
        "sms": "Resignation letter requires re-upload. Please check your email.",
        "log": "Resignation rejected notification sent to {candidate.candidate_email}",
    },

    # --------------------------------------------------------------
    # 5. DOCUMENT FLOW
    # --------------------------------------------------------------
    "docs_pending": {
        "email": {
            "subject": "Upload Joining Documents",
            "text": "Please upload all required joining documents using the secure link provided.",
        },
        "sms": """Dear {candidate.candidate_name},

Greetings from Knowcraft Analytics!

Congratulations on your selection for the position of *{candidate.job.designation.name}* ({candidate.job.department.name}). We are excited to move forward with your onboarding process.

To proceed, please upload the required documents using the link below:
{FRONTEND_URL}/api/application/documents/upload/{candidate.id}

Documents Required:
1. Certificates and Marksheets till Highest Qualification (Mandatory)
2. Last Organization Documents (if applicable):
   - Offer / Appointment Letter
   - Experience & Relieving Letter
   - Increment Letter
   - Last 3 Months Salary Slips
3. Aadhar Card (Mandatory)
4. PAN Card (Mandatory)
5. Passport Size Photograph (Mandatory)

Kindly upload the documents at the earliest to help us proceed with the next steps.

Feel free to reach out in case of any questions.

Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Document upload request sent to {candidate.candidate_email}",
    },
    "docs_uploaded": {
        "email": {
            "subject": "Documents Received Successfully",
            "text": "Thank you. We have received your documents. Our team will verify them shortly.",
        },
        "sms": "Documents received. Verification in progress.",
        "log": "Documents uploaded confirmation sent to {candidate.candidate_email}",
    },
    "review_docs": {
        "email": {
            "subject": "Document Verification in Progress",
            "text": "Your submitted documents are currently under verification by HR.",
        },
        "sms": "Your documents are under verification.",
        "log": "Document review started for {candidate.candidate_email}",
    },
    "docs_unclear": {
        "email": {
            "subject": "Documents Require Re-upload",
            "text": "Some of your uploaded documents were unclear. Please re-upload clear copies using the same link.",
        },
        "sms": """Dear {candidate.candidate_name},

Greetings from Knowcraft Analytics.

Thank you for submitting your documents as part of the recruitment process.

Upon review, we noticed that some of the submitted documents are incomplete or unclear. We kindly request you to re-upload the required documents using the link below:

{FRONTEND_URL}/api/application/documents/upload/{candidate.id}

Please ensure that the files are properly scanned and all information is clearly visible.

If you need any assistance, please feel free to reach out to us.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Documents unclear notification sent to {candidate.candidate_email}",
    },
    "docs_incomplete": {
        "email": {
            "subject": "Documents Incomplete",
            "text": "Some required documents were missing or incomplete. Please upload the complete set using the provided link.",
        },
        "sms": """Dear {candidate.candidate_name},

Greetings from Knowcraft Analytics.

Thank you for submitting your documents as part of the recruitment process.

Upon review, we noticed that some of the submitted documents are incomplete or unclear. We kindly request you to re-upload the required documents using the link below:

{FRONTEND_URL}/api/application/documents/upload/{candidate.id}

Please ensure that the files are properly scanned and all information is clearly visible.

If you need any assistance, please feel free to reach out to us.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Documents incomplete notification sent to {candidate.candidate_email}",
    },
    "docs_approved": {
        "email": {
            "subject": "Documents Approved",
            "text": "All your documents have been successfully verified. Your joining process will now begin.",
        },
        "sms": "All documents approved. Joining process started.",
        "log": "Documents approved notification sent to {candidate.candidate_email}",
    },

    # --------------------------------------------------------------
    # 6. JOINING FLOW
    # --------------------------------------------------------------
    "joining_pending": {
        "email": {
            "subject": "Joining Formalities Initiated",
            "text": "Your joining formalities have been initiated. HR will share the next steps shortly.",
        },
        "sms": """Dear {candidate.candidate_name},

We are pleased to inform you that your joining process has been initiated for the position of *{candidate.job.designation.name}* ({candidate.job.department.name}).

Our HR team will share further details and next steps with you shortly.

We look forward to welcoming you to Knowcraft Analytics.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Joining pending notification sent to {candidate.candidate_email}",
    },
    "joining_poned": {
        "email": {
            "subject": "Joining Date Postponed",
            "text": "Your joining date has been postponed. HR will communicate the revised date shortly.",
        },
        "sms": "Your joining has been postponed. Updated date will be shared soon.",
        "log": "Joining postponed notification sent to {candidate.candidate_email}",
    },
    "joined": {
        "email": {
            "subject": "Welcome to Knowcraft Analytics!",
            "text": "Congratulations! You have successfully joined Knowcraft Analytics. We look forward to your valuable contribution.",
        },
        "sms": "Welcome to Knowcraft Analytics! Congratulations on joining the team as *{candidate.job.designation.name}* ({candidate.job.department.name}).",
        "log": "Joining confirmation sent to {candidate.candidate_email}",
    },

    # --------------------------------------------------------------
    # FINAL
    # --------------------------------------------------------------
    "rejected": {
        "email": {
            "subject": "Application Closed",
            "text": "We thank you for your interest in Knowcraft Analytics. Your application has been closed at this stage.",
        },
        "sms": """Dear {candidate.candidate_name},

Thank you for your interest in opportunities with Knowcraft Analytics.

We regret to inform you that your application has been closed at this stage.

We appreciate the time you invested and wish you success in your future opportunities.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
        "log": "Final rejection sent to {candidate.candidate_email}",
    },
    
    # --------------------------------------------------------------
    # ONBOARDING SURVEYS (CANDIDATE)
    # --------------------------------------------------------------
    "satisfaction_survey": {
        "email": {
            "subject": "30-Day Check-in Survey",
            "text": "Please take a moment to fill out your 30-day onboarding satisfaction survey: {FRONTEND_URL}/candidate/satisfaction-survey/{candidate.id}",
        },
        "sms": "Please check your email or visit {FRONTEND_URL}/candidate/satisfaction-survey/{candidate.id} for your 30-day survey.",
        "log": "30-Day satisfaction survey sent to {candidate.candidate_email}",
    },
    "d90_survey": {
        "email": {
            "subject": "90-Day Check-in Survey",
            "text": "Please take a moment to fill out your 90-day onboarding survey: {FRONTEND_URL}/candidate/90-day-survey/{candidate.id}",
        },
        "sms": "Please check your email or visit {FRONTEND_URL}/candidate/90-day-survey/{candidate.id} for your 90-day survey.",
        "log": "90-Day survey sent to {candidate.candidate_email}",
    },
    "candidate_feedback": {
        "email": {
            "subject": "Candidate Experience Feedback - Knowcraft Analytics",
            "text": "Thank you for your time during our recruitment process. We'd love to hear about your experience.",
        },
        "sms": "Dear {candidate.candidate_name},\n\nThank you for your time during our recruitment process. We'd love to hear about your experience.\nPlease fill the feedback form:\n {FRONTEND_URL}/candidate/feedback/{candidate.id}",
        "log": "Feedback request sent to {candidate.candidate_email}",
    },
    "candidate_feedback_reminder": {
        "email": {
            "subject": "Reminder: Candidate Experience Feedback - Knowcraft Analytics",
            "text": "Reminder: Thank you for your time during our recruitment process. We'd love to hear about your experience.",
        },
        "sms": "Dear {candidate.candidate_name},\n\nReminder: Please take a moment to share your recruitment experience feedback:\n {FRONTEND_URL}/candidate/feedback/{candidate.id}",
        "log": "Feedback reminder sent to {candidate.candidate_email}",
    },

    # --------------------------------------------------------------
    # POST-JOINING STAGES (Triggered by onboarding_tasks.py cron)
    # --------------------------------------------------------------
    # "welcome_joining": {
    #     "email": {
    #         "subject": "Welcome to the Knowcraft Family! Your Joining Day is Almost Here.",
    #         "text": (
    #             "We are thrilled to welcome you to Knowcraft Analytics! "
    #             "Your joining date is just around the corner. "
    #             "Please ensure you have all your original documents ready. "
    #             "Our team will be there to assist you throughout the day."
    #         ),
    #     },
    #     "sms": (
    #         "Dear {candidate.candidate_name}, your joining date at Knowcraft Analytics for the position of {candidate.job.designation.name} ({candidate.job.department.name}) is just 2 days away! "
    #         "Please carry all original documents. We look forward to seeing you."
    #     ),
    #     "log": "Pre-joining welcome sent to {candidate.candidate_email}",
    # },
    "d45_call_candidate_reminder": {
        "email": {
            "subject": "Catch Up call: {candidate.candidate_name}",
            "text": "This is a gentle reminder to join the catch-up call as per the scheduled time.",
        },
        "sms": "Reminder: Join the catch-up call as per the scheduled time.",
        "log": "D45 call reminder sent to {candidate.candidate_email}",
    },
    "d90_call_candidate_reminder": {
        "email": {
            "subject": "Catch Up call: {candidate.candidate_name}",
            "text": "This is a gentle reminder to join the catch-up call as per the scheduled time.",
        },
        "sms": "Reminder: Join the catch-up call as per the scheduled time.",
        "log": "D90 call reminder sent to {candidate.candidate_email}",
    },
    "login_request_reminder": {
        "email": {
            "subject": "Action Required: Complete Your Joining Documents",
            "text": (
                "Welcome aboard! We noticed that your joining documents are still pending. "
                "Please complete the document upload process at the earliest to ensure your account activation and payroll onboarding are not delayed."
            ),
        },
        "sms": (
            "Dear {candidate.candidate_name}, your joining documents are still pending. "
            "Please upload them at the earliest to avoid delays in your account setup."
        ),
        "log": "Login/doc reminder sent to {candidate.candidate_email}",
    },
    "satisfaction_survey": {
        "email": {
            "subject": "30-Day Check-In: We'd Love Your Feedback!",
            "text": (
                "Congratulations on completing your first 30 days at Knowcraft Analytics! "
                "We hope your journey has been smooth and fulfilling. "
                "Please take a moment to fill in our short Satisfaction Survey — "
                "your feedback helps us continuously improve the onboarding experience for everyone."
            ),
        },
        "sms": (
            "Hi {candidate.candidate_name}, you've completed 30 days at Knowcraft Analytics! "
            "Please fill our quick satisfaction survey. Your feedback matters to us."
        ),
        "log": "30-day satisfaction survey sent to {candidate.candidate_email}",
    },
    "d90_survey": {
        "email": {
            "subject": "90-Day Onboarding Survey - Your Feedback is Valuable",
            "text": (
                "Congratulations on reaching your 90-day milestone at Knowcraft Analytics! "
                "We'd like to hear about your full onboarding experience, role clarity, support received, "
                "and any suggestions for improvement. Please complete our 90-Day Survey using the link below. "
                "Your responses are saved directly to our database and help shape future improvements."
            ),
        },
        "sms": (
            "Hi {candidate.candidate_name}, it's your 90-day mark at Knowcraft! "
            "Please complete the 90 day survey form. Link in email. Your input is saved in our DB."
        ),
        "log": "90-day survey form sent to {candidate.candidate_email}",
    },
    # --------------------------------------------------------------
    # ESIGN / ZOHO SIGN FLOW (for statutory documents)
    # --------------------------------------------------------------
    "esign_request": {
        "email": {
            "subject": "Action Required: Sign Your Onboarding Documents",
            "text": (
                "Your statutory onboarding documents have been sent for e-signature via Zoho Sign. "
                "Please review and digitally sign them promptly using the secure link in the Zoho Sign email."
            ),
        },
        "sms": (
            "Dear {candidate.candidate_name}, your onboarding documents (SA, NDA, KRA etc.) have been "
            "sent for e-signature. Check your email (incl. spam) for the Zoho Sign link and sign ASAP."
        ),
        "log": "E-sign request sent to {candidate.candidate_email}",
    },
    "esign_reminder": {
        "email": {
            "subject": "Reminder: Pending E-Signature Documents",
            "text": (
                "This is a reminder that you still have pending documents requiring your e-signature: "
                "{pending_docs}. Please complete them using the Zoho Sign link from our previous email."
            ),
        },
        "sms": (
            "Reminder: Pending e-sign docs ({pending_docs}). Please sign them via Zoho Sign link sent earlier."
        ),
        "log": "E-sign reminder sent to {candidate.candidate_email} for pending docs",
    },
    "d5_document_verification": {
        "email": {
            "subject": "Action Required: Verify Your Documents and Details",
            "text": (
                "Welcome to Knowcraft Analytics! "
                "As part of your onboarding process, we request you to please verify the details and documents "
                "you submitted to ensure accuracy and authenticity. "
                "Please check your work email and verify your information as soon as possible."
            ),
        },
        "sms": (
            "Hi {candidate.candidate_name}, please check your work email to verify your documents and details as part of the onboarding process."
        ),
        "log": "D5 document verification email sent to {candidate.candidate_email}",
    },
    "welcome_wfo": {
        "email": {
            "subject": "Welcome to Knowcraft Analytics!",
            "text": "Welcome to Knowcraft Analytics! We are delighted to have you join our team and look forward to the knowledge, skills, and enthusiasm you will bring to the organization.",
        },
        "sms": "Welcome to Knowcraft Analytics! We are delighted to have you join our team as {candidate.job.designation.name} ({candidate.job.department.name}).",
        "log": "Welcome WFO email sent to {candidate.candidate_email}",
    },
    "welcome_wfh": {
        "email": {
            "subject": "Welcome to Knowcraft Analytics!",
            "text": "A very warm welcome to Knowcraft Analytics! We are excited to have you join our team and look forward to supporting you as you begin your journey with us in a remote work setup.",
        },
        "sms": "A very warm welcome to Knowcraft Analytics! We are excited to have you join our team as {candidate.job.designation.name} ({candidate.job.department.name}) remotely.",
        "log": "Welcome WFH email sent to {candidate.candidate_email}",
    },
    "day0_candidate_welcome": {
        "email": {
            "subject": "Welcome Aboard! - Knowcraft Analytics",
            "text": (
                "Welcome Aboard!\n\n"
                "Knowcraft is pleased to announce a new addition in our team: {candidate.candidate_name}.\n\n"
                "On behalf of the Knowcraft family, let us extend a warm welcome and wish you a long and mutually rewarding relationship.\n\n"
                "Best Regards,\nHuman Resources Team"
            ),
        },
        "sms": "Welcome Aboard! Knowcraft is pleased to welcome you to the team. — Human Resources Team",
        "log": "Day 0 candidate welcome email sent to {candidate.candidate_email}",
    },
    "document_signoff": {
        "email": {
            "subject": "Action Required: Complete Onboarding Document Sign-Off",
            "text": "As part of your onboarding process, we request you to review and complete the sign-off of the onboarding documents shared with you.",
        },
        "sms": "Please review and complete the sign-off of your onboarding documents at the earliest.",
        "log": "Onboarding document sign-off email sent to {candidate.candidate_email}",
    },
    "hr_handbook": {
        "email": {
            "subject": "HR Handbook",
            "text": "Welcome to Knowcraft Analytics! Attached to this email is the HR Handbook. Please go through it carefully to familiarize yourself with company policies and benefits.",
        },
        "sms": "Welcome to Knowcraft Analytics! Please check your email for the HR Handbook.",
        "log": "HR Handbook sent to {candidate.candidate_email}",
    },
    "culture_values": {
        "email": {
            "subject": "Exploring the Culture and Values of Knowcraft",
            "text": "As we continue to grow together, please review the attached handbook on Knowcraft's Culture and Values.",
        },
        "sms": "Please check your email for Knowcraft's Culture and Values Handbook.",
        "log": "Culture and Values Handbook sent to {candidate.candidate_email}",
    },
    "chatbot_manual": {
        "email": {
            "subject": "Introducing HR Buddy - MS Teams Chatbot User Manual",
            "text": "Please find attached the user manual outlining simple steps to install our HR Buddy Chatbot in Microsoft Teams.",
        },
        "sms": "Please check your email for the HR Buddy MS Teams Chatbot User Manual.",
        "log": "Chatbot User Manual sent to {candidate.candidate_email}",
    },
    "kai_mascot": {
        "email": {
            "subject": "Say Hello to KAI 🤖 Crafter Happiness Mascot!",
            "text": "A quick reminder to check your Microsoft Teams — KAI (Knowcraft + AI + Intelligence) is waiting to hear from you!",
        },
        "sms": "Check Microsoft Teams! KAI Crafter Happiness Mascot is waiting for your weekly check-in.",
        "log": "KAI Mascot reminder sent to {candidate.candidate_email}",
    },
    "posh_policy": {
        "email": {
            "subject": "Prevention of Sexual Harassment (POSH) Policy & Guidelines",
            "text": "Knowcraft Analytics is committed to a safe and inclusive workplace. Attached is our POSH Policy for your review.",
        },
        "sms": "Please check your email for Knowcraft's POSH Policy & Guidelines.",
        "log": "POSH Policy sent to {candidate.candidate_email}",
    },
    "tagged_candidate": {
        "email": {
            "subject": "Thank You for Your Interest in Knowcraft Analytics Private Limited",
            "text": "",
        },
        "log": "Tagged Candidate email sent to {candidate.candidate_email}",
    },
}

def notify_candidate(candidate: Any, stage: str, cc: list = None, feedback_link: str = None, extra_context: dict = None) -> bool:
    """
    Unified notification dispatcher.

    Parameters
    ----------
    candidate : Any
        Object that must expose at least ``email`` and optionally ``name`` and ``phone``.
    stage : str
        One of the keys defined in ``_NOTIFICATION_MAP`` (or any value you add there).

    Returns
    -------
    bool
        ``True`` if **all** requested channels succeeded, ``False`` otherwise.
    """
    # Private Job Check: No automated communications for private records
    try:
        if hasattr(candidate, 'job') and candidate.job and candidate.job.is_private:
            logger.info("Skipping automated notification for private job: %s (stage=%s)", 
                        candidate.job.id, stage)
            return True
    except Exception as e:
        logger.error("Error checking privacy status in notify_candidate: %s", e)

    if stage == "welcome_joining":
        logger.info("Routing legacy 'welcome_joining' stage to send_welcome_email (welcome_wfo/welcome_wfh only).")
        return send_welcome_email(candidate=candidate, cc=cc)

    cfg = _NOTIFICATION_MAP.get(stage)
    if not cfg:
        logger.warning("No notification config for stage '%s'", stage)
        return False

    if cc is None:
        cc = []

    success = True

    email_cfg = cfg.get("email")
    sms_text = cfg.get("sms")
    extra_context = extra_context or {}

    # ---------- EMAIL ----------
    
    if email_cfg:
        raw_attachments = extra_context.get("attachments", [])
        attachments = []
        for att in raw_attachments:
            if isinstance(att, str) and (att.startswith("http://") or att.startswith("https://")):
                try:
                    import urllib.parse
                    import requests
                    res = requests.get(att, timeout=30)
                    filename = urllib.parse.unquote(att.split("/")[-1])
                    mimetype = res.headers.get("Content-Type", "application/pdf")
                    if len(res.content) > 15 * 1024 * 1024:
                        logger.warning("Attachment %s exceeds 15MB (%0.2f MB). Using in-email download link instead to prevent SMTP limits.", filename, len(res.content)/(1024*1024))
                    else:
                        attachments.append((filename, res.content, mimetype))
                except Exception as err:
                    logger.error("Failed downloading attachment from URL %s: %s", att, err)
            else:
                attachments.append(att)
        # attach_factory = email_cfg.get("attachments_factory")
        # if attach_factory:
        #     try:
        #         pdf = attach_factory(candidate)
        #         attachments = [pdf]
        #     except Exception as exc:
        #         logger.error("Failed to generate attachment for %s: %s", candidate.candidate_email, exc)
        #         success = False
        sign_url = None
        pending_docs_html = None
        if cfg.get("opensign"):
            try:
                # Call OpenSign API
                sign_url,form_id = send_to_opensign_and_get_link(candidate=candidate)
                from django.core.cache import cache
                cache.set(f"opensign_form_{form_id}", str(candidate.id), timeout=60*60*24)  # e.g. 24h

                # Inject URL into email text
                email_cfg["text"] = email_cfg["text"].format(sign_url=sign_url)

            except Exception as exc:
                logger.exception("Failed OpenSign flow: %s", exc)
                success = False
        schedule_link = None
        if cfg.get("schedule_link"):
            try:
                mrf = candidate.job.mrf
                from slots.models import Interviewer
                # from rest_framework.test import APIRequestFactory
                # from mrf.views import MRFViewSet
                # request = APIRequestFactory().get(f'api/mrf/mrfs/{mrf.id}/interviewers/')
                # response = MRFViewSet.as_view({'get':"list"})(request)
                # resp = response.data
                if stage == 'shortlisted':
                    interviewer_email = mrf.interviewer_email_1
                elif stage == "interview_next_2":
                    interviewer_email = mrf.interviewer_email_2
                elif stage == "interview_next_3":
                    interviewer_email = mrf.interviewer_email_3
                elif stage == "interview_next_final":
                    interviewer_email = mrf.interviewer_email_final
                elif stage == "interview_next_management_client":
                    interviewer_email = mrf.interviewer_email_management_client
                interviewer = Interviewer.objects.filter(email=interviewer_email).first()
                if interviewer:
                    interviewer_id = interviewer.id
                else:
                    interviewer_id = None
                schedule_link = (
                        f"{FRONTEND_URL}/api/slots/available/"
                        f"?candidate_id={candidate.id}&interviewer_id={interviewer_id}"
                    )
                email_cfg["text"] = email_cfg.get("text", "").format(schedule_link=schedule_link)
                if sms_text:
                    sms_text = sms_text.format(schedule_link=schedule_link)
            except Exception as e:
                logger.warning("Schedule link generation failed: %s", e)
        try:
            html_template = HTML_TEMPLATES.get(stage)
            if not html_template:
                logger.warning("No HTML template for stage %s", stage)
                html_template = "<p>{text}</p>"

            formatted_text = email_cfg.get("text", "")
            format_dict = {
                "FRONTEND_URL": FRONTEND_URL,
                "candidate": candidate,
                **extra_context
            }
            if "{" in formatted_text:
                try:
                    formatted_text = formatted_text.format(**format_dict)
                except (KeyError, ValueError) as e:
                    logger.warning("Text formatting error for %s: %s", stage, e)

            # Unified routing: pre-DOJ → personal email; Day 0+ → work email only
            if hasattr(candidate, 'refresh_from_db'):
                try:
                    candidate.refresh_from_db(fields=['work_email', 'candidate_email', 'joining_date'])
                except Exception:
                    pass
            recipient_email = resolve_candidate_outbound_email(candidate)

            if not recipient_email:
                logger.warning(
                    "No suitable outbound email for candidate %s (stage=%s). "
                    "Pre-DOJ needs personal email; Day 0+ needs work_email.",
                    getattr(candidate, 'id', 'unknown'),
                    stage,
                )
                success = False
            else:
                template_context = {
                    "candidate": candidate,
                    "sign_url": sign_url,
                    "schedule_link": schedule_link,
                    "feedback_link": feedback_link,
                    "text": formatted_text,
                    "FRONTEND_URL": FRONTEND_URL,
                    **extra_context
                }
                if stage in ("welcome_wfo", "welcome_wfh"):
                    raw_office = template_context.get("office_address") or resolve_welcome_office_address(candidate)
                    office_city, formatted_office_address = resolve_welcome_office_display(raw_office)
                    template_context.setdefault("reporting_time", "10:30 AM")
                    template_context["office_address"] = formatted_office_address
                    template_context.setdefault("office_city", office_city)
                    template_context.setdefault("formatted_doj", format_welcome_doj(getattr(candidate, "joining_date", None)))
                    poc_details, poc_signoff = resolve_welcome_poc(office_city)
                    template_context.setdefault("hr_contact_details", poc_details)
                    template_context.setdefault("hr_signoff_name", poc_signoff)
                try:
                    has_onboarding_form = getattr(candidate, 'onboarding_form', None) is not None
                except ObjectDoesNotExist:
                    has_onboarding_form = False
                # For onboarding emails, CC should be internal HRs, not talent@knowcraft.in
                is_onboarding_stage = bool(
                    has_onboarding_form and 
                    stage in [
                        "welcome_wfo", "welcome_wfh", "day0_candidate_welcome",
                        "hr_handbook", "culture_values",
                        "posh_policy", "chatbot_manual", "kai_mascot", "d5_document_verification",
                        "satisfaction_survey", "d90_survey",
                        "d45_call_candidate_reminder", "d90_call_candidate_reminder",
                    ]
                )
                if is_onboarding_stage:
                    from .cc_rules import normalize_single_recipient_and_cc

                    final_cc = [c for c in (cc or []) if c]
                    try:
                        hr_recipients = resolve_internal_emails(candidate, ["hr"])
                        for hr_email in hr_recipients:
                            if hr_email and hr_email.lower() != (recipient_email or "").lower() and hr_email not in final_cc:
                                final_cc.append(hr_email)
                    except Exception as e:
                        logger.warning(f"Could not resolve internal HR emails for CC: {e}")
                    recipient_email, final_cc = normalize_single_recipient_and_cc(
                        recipient_email,
                        final_cc,
                        always_cc_hr=True,
                    )
                    use_default_cc = True
                else:
                    final_cc = cc
                    use_default_cc = True

                # Resolve {candidate.xxx} placeholders in subject
                raw_subject = email_cfg["subject"]
                try:
                    formatted_subject = raw_subject.format(candidate=candidate, **extra_context)
                except Exception:
                    formatted_subject = raw_subject

                send_email(
                    to=recipient_email,
                    subject=formatted_subject,
                    text=formatted_text,
                    cc=final_cc,
                    template=html_template.format(**template_context),
                    attachments=attachments,
                    use_default_cc=use_default_cc,
                    event=stage if is_onboarding_stage else "onboarding_stage_update",
                    email_type="candidate",
                    candidate=candidate
                )
        except Exception as exc:
            logger.exception("Email failed for %s (stage=%s): %s", getattr(candidate, 'candidate_email', 'unknown'), stage, exc)
            success = False

    # ---------- SMS ----------
    
    if sms_text and getattr(candidate, "candidate_phone", None):
        try:
            formatted_sms_text = format_notification_text(sms_text, candidate=candidate, FRONTEND_URL=FRONTEND_URL)
            send_text(candidate.candidate_phone, formatted_sms_text)
        except Exception as exc:
            logger.exception("SMS failed for %s (stage=%s): %s", getattr(candidate, "candidate_phone", "unknown"), stage, exc)
            success = False

    # ---------- LOG ----------
    log_msg = cfg.get("log")
    if log_msg:
        try:
            # Use safe formatter to handle mocks/SimpleNamespace missing attrs (e.g. no candidate_email)
            formatted = format_notification_text(log_msg, candidate=candidate)
            logger.info(formatted)
        except Exception as exc:
            logger.exception("Log formatting failed: %s", exc)

    return success

NOTIFY_INTERNAL_MAP = {
    # "applied": {
    #     "receivers": ["consultant", "referer"],
    #     "subject": "New Candidate Application Received",
    #     "body": "A new candidate has applied and requires initial review.",
    #     "sms": "New candidate applied. Please review.",
    # },
    # "interview_pending_1": {
    #     "receivers": ["interviewer"],
    #     "subject": "Interview Pending",
    #     "body": "The candidate is ready for interview scheduling.",
    #     "sms": "Interview pending for assigned candidate.",
    # },
    # "interview_pending_2": {
    #     "receivers": ["interviewer"],
    #     "subject": "Interview Pending",
    #     "body": "The candidate is ready for interview scheduling.",
    #     "sms": "Interview pending for assigned candidate.",
    # },
    # "interview_pending_3": {
    #     "receivers": ["interviewer"],
    #     "subject": "Interview Pending",
    #     "body": "The candidate is ready for interview scheduling.",
    #     "sms": "Interview pending for assigned candidate.",
    # },
    # "interview_pending_final": {
    #     "receivers": ["interviewer"],
    #     "subject": "Interview Pending",
    #     "body": "The candidate is ready for interview scheduling.",
    #     "sms": "Interview pending for assigned candidate.",
    # },
    # "interview_done_1": {
    #     "receivers": ["interviewer"],
    #     "subject": "Interview Pending",
    #     "body": "The candidate is ready for interview scheduling.",
    #     "sms": "Interview pending for assigned candidate.",
    # },
    # "interview_done_2": {
    #     "receivers": ["interviewer"],
    #     "subject": "Interview Pending",
    #     "body": "The candidate is ready for interview scheduling.",
    #     "sms": "Interview pending for assigned candidate.",
    # },
    # "interview_done_final": {
    #     "receivers": ["interviewer"],
    #     "subject": "Interview Pending",
    #     "body": "The candidate is ready for interview scheduling.",
    #     "sms": "Interview pending for assigned candidate.",
    # },
    "shortlisted": {
        "receivers": ["hr",'referral'],
        "subject": "Selected for interview",
        "body": "The candidate is ready for interview scheduling.",
        "sms": """Dear HR Team,

The candidate {candidate.candidate_name} has been shortlisted.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Please proceed with the next steps in the hiring process.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_next_2": {
        "receivers": ["interviewer","hr"],
        "subject": "Selected for next round of interview",
        "body": "The candidate is ready for interview scheduling.",
        "sms": """Dear HR Team,

The candidate {candidate.candidate_name} has successfully cleared the HR round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Please proceed with the next stage of the hiring process.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_next_3": {
        "receivers": ["interviewer","hr"],
        "subject": "Selected for next round of interview",
        "body": "The candidate is ready for interview scheduling.",
        "sms": """Dear HR Team,

The candidate {candidate.candidate_name} has successfully cleared the Technical round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Please proceed with the next stage.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_next_final": {
        "receivers": ["interviewer","hr"],
        "subject": "Selected for next round of interview",
        "body": "The candidate is ready for interview scheduling.",
        "sms": """Dear HR Team,

The candidate {candidate.candidate_name} has successfully cleared the Case Study round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Please proceed with the next stage.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_rejected_1": {
        "receivers": ["interviewer",'referral'],
        "subject": "Candidate rejection",
        "body": "The candidate is rejected in First round of interview.",
        "sms": """Dear Team,

The candidate {candidate.candidate_name} has been rejected following the HR interview round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_rejected_2": {
        "receivers": ["interviewer",'referral'],
        "subject": "Candidate rejection",
        "body": "The candidate is rejected in Second round of interview.",
        "sms": """Dear Team,

The candidate {candidate.candidate_name} has been rejected following the Technical interview round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_rejected_3": {
        "receivers": ["interviewer",'referral'],
        "subject": "Candidate rejection",
        "body": "The candidate is rejected in Third round of interview.",
        "sms": """Dear Team,

The candidate {candidate.candidate_name} has been rejected following the Case Study interview round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_rejected_final": {
        "receivers": ["interviewer",'referral'],
        "subject": "Candidate rejection",
        "body": "The candidate is rejected in Fianl round of interview.",
        "sms": """Dear Team,

The candidate {candidate.candidate_name} has been rejected following the Final interview round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_pending_management_client": {
        "receivers": ["interviewer"],
        "subject": "Interview Pending (Management / Client)",
        "body": "The candidate is ready for management/client interview scheduling.",
        "sms": "Management/client interview pending for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "interview_next_management_client": {
        "receivers": ["interviewer", "hr"],
        "subject": "Selected for Management / Client Interview",
        "body": "The candidate has been selected for the management/client interview round.",
        "sms": """Dear HR Team,

The candidate {candidate.candidate_name} has successfully cleared the Final round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Please proceed with the next stage.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "interview_rejected_management_client": {
        "receivers": ["interviewer", "referral"],
        "subject": "Candidate Rejected (Management / Client Round)",
        "body": "The candidate is rejected in the management/client interview round.",
        "sms": """Dear Team,

The candidate {candidate.candidate_name} has been rejected following the Management / Client interview round.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "approval_pending": {
        "receivers": ["department_head"],
        "subject": "Approval Required for Candidate",
        "body": "Candidate is pending managerial approval.",
        "sms": "Candidate approval required for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "approved": {
        "receivers": ["hr",'referral'],
        "subject": "Candidate Approved",
        "body": "Candidate has been approved. Move to next steps.",
        "sms": "Candidate {candidate.candidate_name} approved (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "approval_rejected": {
        "receivers": ["hr"],
        "subject": "Candidate Approval Rejected",
        "body": "Approval manager has rejected the candidate’s profile.",
        "sms": """Dear HR Team,

The candidate {candidate.candidate_name} was not approved during the approval stage.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Please take the necessary action to close the process.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    # "salary_docs_uploaded": {
    #     "receivers": ["hr"],
    #     "subject": "Salary Documents Uploaded",
    #     "body": "Salary documents have been uploaded. Review required.",
    #     "sms": "Candidate salary documents uploaded.",
    # },
    # "salary_annexure_prep": {
    #     "receivers": ["hr"],
    #     "subject": "Prepare Salary Annexure",
    #     "body": "Start preparing the salary annexure for the candidate.",
    #     "sms": "Prepare salary annexure.",
    # },
    # "salary_annexure_sent": {
    #     "receivers": ["hr_manager"],
    #     "subject": "Salary Annexure Sent for Approval",
    #     "body": "Salary annexure has been sent for managerial approval.",
    #     "sms": "Salary annexure approval pending.",
    # },
    # "approved_annexure": {
    #     "receivers": ["hr"],
    #     "subject": "Salary Annexure Approved",
    #     "body": "Salary annexure has been approved.",
    #     "sms": "Salary annexure approved.",
    # },
    # "rejected_annexure": {
    #     "receivers": ["hr"],
    #     "subject": "Salary Annexure Rejected",
    #     "body": "Salary annexure has been rejected. Further action required.",
    #     "sms": "Salary annexure rejected.",
    # },
    "offer_pending": {
        "receivers": ["hr"],
        "subject": "Offer Letter Pending",
        "body": "Prepare and send the offer letter to the candidate.",
        "sms": "Offer letter preparation pending for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "offer_accepted": {
        "receivers": ["hr"],
        "subject": "Offer Accepted by Candidate",
        "body": "Candidate has accepted the offer.",
        "sms": """Dear {reciever_name},

This is to inform you that {candidate.candidate_name} has formally accepted the offer for the position of {candidate.job.designation.name}.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Please proceed with the next onboarding steps.

Kindly let us know if any additional details are required.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "offer_rejected": {
        "receivers": ["consultancy","hr","hr_manager"],
        "subject": "Offer Rejected",
        "body": "Candidate has rejected the offer.",
        "sms": """Dear {reciever_name},

This is to inform you that {candidate.candidate_name} has declined the offer for the position of {candidate.job.designation.name}.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

Please proceed with the necessary updates and further hiring actions.

Kindly let us know if any additional information is required.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    # "resignation_uploaded": {
    #     "receivers": ["hr"],
    #     "subject": "Resignation Uploaded",
    #     "body": "Candidate's resignation has been uploaded.",
    #     "sms": "Resignation document uploaded.",
    # },
    "docs_uploaded": {
        "receivers": ["hr"],
        "subject": "Documents Uploaded",
        "body": "Candidate has uploaded joining documents.",
        "sms": """Dear {reciever_name},

This is to inform you that the candidate *{candidate.candidate_name}* has successfully uploaded all the required documents.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

You may review the documents and proceed with the next steps of evaluation and onboarding.

Please let us know if any additional information is required.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "joining_pending": {
        "receivers": ["hr", "internal_team", "admin", "department_head"],
        "subject": "Joining Pending",
        "body": "Candidate is pending joining. Prepare required steps.",
        "sms": "Candidate {candidate.candidate_name} joining pending (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "joining_poned": {
        "receivers": ["hr", "department_head"],
        "subject": "Joining Postponed",
        "body": "Candidate has postponed the joining date.",
        "sms": """Dear {reciever_name},

This is to inform you that {candidate.candidate_name} has not joined on the scheduled joining date for the position of {candidate.job.designation.name}.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

The joining has been postponed. Kindly review and advise on the next course of action.

Please let us know if any follow-up is required.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "joined": {
        "receivers": ["hr", "internal_team", "admin", "department_head", "consultancy", "referer"],
        "subject": "Candidate Joined",
        "body": "Candidate has joined successfully.",
        "sms": """Dear Team,

We are pleased to inform you that {candidate.candidate_name} has successfully joined the organization. Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}.

We wish them a successful journey with Knowcraft Analytics.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },
    "duplicate_rejected": {
        "receivers": ["consultancy"],
        "subject": "Duplicate Profile Rejected",
        "body": "Candidate profile rejected due to duplication.",
        "sms": "Duplicate profile rejected.",
    },
    "rejected": {
        "receivers": ["consultancy", "department_head", "hr",'referral'],
        "subject": "Candidate Rejected",
        "body": "Candidate profile has been rejected.",
        "sms": """Dear Team,

The candidate {candidate.candidate_name} has been rejected.
Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}

This concludes the hiring process for this profile.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""",
    },

    # --------------------------------------------------------------
    # POST-JOINING / ONBOARDING MILESTONE INTERNAL NOTIFICATIONS
    # --------------------------------------------------------------
    "onboarding_initiation_reminder": {
        "receivers": ["hr"],
        "subject": "Action Required: Onboarding Initiation Pending",
        "body": "The onboarding initiation form for {candidate.candidate_name} is pending. Please fill it immediately to start the onboarding task sequence.",
        "sms": "Onboarding initiation pending for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}). Please fill it ASAP.",
    },
    "missing_work_email_reminder": {
        "receivers": ["hr", "it_team"],
        "subject": "Action Required: Work Email Missing for Joiner",
        "body": "The work email for {candidate.candidate_name} has not been updated in the system yet. Post-joining emails and onboarding tasks are currently halted. Please update the work email immediately.",
        "sms": "Work email missing for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}). Post-joining emails halted. Please update ASAP.",
    },
    "doj_minus_15_it_team": {
        "receivers": ["it_team", "admin"],
        "subject": "Upcoming Joiner - IT Procurement Reminder ({candidate.joining_date})",
        "body": "Candidate {candidate.candidate_name} is joining on {candidate.joining_date}. Please ensure laptop procurement and account setup via ManageEngine.",
        "sms": "Upcoming joiner {candidate.candidate_name} on {candidate.joining_date} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}) - prepare IT assets.",
    },
    "doj_minus_7_hod": {
        "receivers": ["department_head"],
        "subject": "Upcoming Team Member Joining (7 Days)",
        "body": "New team member {candidate.candidate_name} joining your department in 7 days. Please prepare for onboarding.",
        "sms": "New joiner {candidate.candidate_name} for your team in 7 days (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "doj_minus_7_admin": {
        "receivers": ["admin"],
        "subject": "New Office Joiner Preparations (7 Days)",
        "body": "Candidate {candidate.candidate_name} (office joiner) arriving in 7 days. Please arrange seating and access card.",
        "sms": "Office joiner preparations required for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "hod_assignment_reminder": {
        "receivers": ["hr", "hr_manager"],
        "subject": "Action Required: Head of Department Not Assigned – {candidate.candidate_name}",
        "body": "The Head of Department (HOD) has not been assigned for {candidate.candidate_name}. Please assign the HOD in HRMS so that the correct person receives onboarding notifications (30-day surveys, escalation alerts).",
        "sms": "Action required: Please assign HOD for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}) in HRMS.",
    },
    "reporting_manager_assignment_reminder": {
        "receivers": ["hr", "hr_manager"],
        "subject": "Action Required: Reporting Manager Not Assigned – {candidate.candidate_name}",
        "body": "A Reporting Manager has not been assigned for {candidate.candidate_name}. Please assign the Reporting Manager in HRMS so the correct person receives onboarding communications and can review ZingHR requests.",
        "sms": "Action required: Please assign a Reporting Manager for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}) in HRMS.",
    },
    "bgv_escalation": {
        "receivers": ["hr", "admin"],
        "subject": "ESCALATION: BGV Pending Beyond 7 Days",
        "body": "BGV for candidate {candidate.candidate_name} is still pending 7+ days post-joining. Please review and resolve immediately.",
        "sms": "BGV ESCALATION for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}) - action required.",
    },
    "satisfaction_survey_hod_junior": {
        "receivers": ["department_head"],
        "subject": "30-Day HOD Satisfaction Survey – Action Required",
        "body": "Please complete the 30-day HOD satisfaction survey for {candidate.candidate_name} using the link in your email.",
        "sms": "Please complete the 30-day HOD survey for new joiner {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "satisfaction_survey_hod_senior": {
        "receivers": ["department_head"],
        "subject": "30-Day HOD Satisfaction Survey (Senior) – Action Required",
        "body": "Please complete the 30-day HOD satisfaction survey (senior level) for {candidate.candidate_name} using the link in your email.",
        "sms": "Please complete the 30-day HOD senior survey for new joiner {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "schedule_checkin_call_reminder": {
        "receivers": ["hr"],
        "subject": "Action Required: Schedule 45-Day Check-In Call",
        "body": "Please schedule the 45-day check-in call with {candidate.candidate_name} via Microsoft Teams and update the HRMS flag.",
        "sms": "Schedule 45-day check-in for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "schedule_final_review_reminder": {
        "receivers": ["hr"],
        "subject": "Action Required: Schedule 90-Day Final Review",
        "body": "Please schedule the 90-day final review call with {candidate.candidate_name}. Mark as complete in HRMS to close onboarding.",
        "sms": "Schedule 90-day final review for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "d45_call_not_scheduled_escalation": {
        "receivers": ["hr", "admin"],
        "subject": "Escalation: 45-Day Check-In Call Not Scheduled – {candidate.candidate_name}",
        "body": (
            "5 reminders have been sent to HR to schedule the 45-Day Check-In Call "
            "for {candidate.candidate_name}, but the call has not been scheduled yet. "
            "Please take immediate action."
        ),
        "sms": "Escalation: D45 call not scheduled after 5 reminders for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "d90_call_not_scheduled_escalation": {
        "receivers": ["hr", "admin"],
        "subject": "Escalation: 90-Day Final Review Call Not Scheduled – {candidate.candidate_name}",
        "body": (
            "5 reminders have been sent to HR to schedule the 90-Day Final Review Call "
            "for {candidate.candidate_name}, but the call has not been scheduled yet. "
            "Please take immediate action."
        ),
        "sms": "Escalation: D90 call not scheduled after 5 reminders for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "buddy_assigned": {
        "receivers": ["hr", "department_head"],
        "subject": "Buddy Program | New Joiner Buddy Assignment",
        "body": "Buddies have been assigned to {candidate.candidate_name}. Please ensure they connect within first week.",
        "sms": "Buddies assigned for new joiner {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "work_email_reminder": {
        "receivers": ["hr", "admin", "department_head"],
        "subject": "Action Required: Work Email Not Set for New Joiner",
        "body": "The work email for {candidate.candidate_name} has not been configured yet. Please set it up in the HRMS to enable document signing and survey delivery.",
        "sms": "Work email missing for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}). Please set it up in HRMS.",
    },
    "it_team_ticket_created": {
        "receivers": ["it_team", "admin"],
        "subject": "New Onboarding IT Ticket Created",
        "body": "IT ticket {candidate.it_ticket_ref} created for onboarding of {candidate.candidate_name}. Please monitor and complete setup.",
        "sms": "New IT onboarding ticket created for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
    "it_ticket_close_request": {
        "receivers": ["it_team"],
        "subject": "Action Required: Close Onboarding IT Ticket for {candidate.candidate_name}",
        "body": "The 90-day onboarding period for {candidate.candidate_name} is complete. Please close their onboarding IT ticket.",
        "sms": "Please close the onboarding IT ticket for {candidate.candidate_name} (Department: {candidate.job.department.name} | Designation: {candidate.job.designation.name}).",
    },
}

ONBOARDING_STRICT_HOD_EMAIL_STAGES = {
    "missing_work_email_reminder",
    "doj_minus_7_hod",
    "satisfaction_survey_hod_junior",
    "satisfaction_survey_hod_senior",
    "buddy_assigned",
    "work_email_reminder",
    # Post-joining call-related stages (schedule_checkin_call_reminder, schedule_final_review_reminder,
    # d45_call_not_scheduled_escalation, d90_call_not_scheduled_escalation) use strict_hod_email=True.
    # This **prevents** any legacy mrf.requested_by / department-head fallback and ensures HR-only routing
    # (no HOD email is ever added for these stages).
    "schedule_checkin_call_reminder",
    "schedule_final_review_reminder",
    "d45_call_not_scheduled_escalation",
    "d90_call_not_scheduled_escalation",
}


def resolve_internal_emails(candidate,receivers: list[str],*,strict_hod_email: bool = False,) -> list[str]:
    emails = set()

    job = getattr(candidate, "job", None)
    if not job:
        logger.error(f"No job linked with candidate {candidate.id}")
        return []

    mrf = getattr(job, "mrf", None)

    def add_email(email):
        if email:
            emails.add(email)

    def add_user(user):
        if user and getattr(user, "email", None):
            emails.add(user.email)

    def add_users(qs):
        for user in qs:
            add_user(user)

    try:

        for role in receivers:

            # =========================
            # HR (MULTI + OLD SUPPORT)
            # =========================
            if role == "hr":
                add_user(getattr(job, "assigned_to_internal_hr", None))

                if hasattr(job, "assigned_internal_hrs"):
                    add_users(job.assigned_internal_hrs.all())

                continue

            # =========================
            # INTERVIEWERS (FIXED)
            # =========================
            if role == "interviewer" and mrf:

            #     status = candidate.status

            #     if status in ["interview_pending_1","interview_done_1","interview_rejected_1","shortlisted"]:
            #         add_email(getattr(mrf, "interviewer_email_1", None))

            #     elif status in ["interview_pending_2","interview_done_2","interview_rejected_2","interview_next_2"]:
            #         # support both field & M2M
            #         add_email(getattr(mrf, "interviewer_email_2", None))
            #         if hasattr(mrf, "technical_interviewers"):
            #             add_users(mrf.technical_interviewers.all())

            #     elif status in ["interview_pending_3","interview_done_3","interview_rejected_3","interview_next_3"]:
            #         add_email(getattr(mrf, "interviewer_email_3", None))

            #     elif status in ["interview_pending_final","interview_done_final","interview_rejected_final","interview_next_final"]:
            #         add_email(getattr(mrf, "interviewer_email_final", None))

            #     elif status in ["interview_pending_management_client","interview_done_management_client","interview_rejected_management_client","interview_next_management_client"]:
            #         add_email(getattr(mrf, "interviewer_email_management_client", None))

                continue

            # =========================
            # CONSULTANCY (MULTI + OLD)
            # =========================
            if role == "consultancy":
                if candidate.source == 'consultancy':
                    application_link = getattr(candidate, "application_link", None)
                    if application_link:
                        submitting_consultancy = getattr(application_link, "created_by", None)
                        add_user(submitting_consultancy)

                continue

            # =========================
            # DEPARTMENT HEAD
            # =========================
            if role == 'department_head':
                hod = getattr(candidate, 'hod_email', None)
                if hod:
                    add_email(hod)
                elif mrf and not strict_hod_email:
                    # Preserve the legacy fallback outside onboarding notices.
                    user = getattr(mrf, "requested_by", None)
                    if user:
                        add_user(user)
                    hod_email = mrf.requested_by.email if getattr(mrf, "requested_by", None) and getattr(mrf.requested_by, "email", None) else None
                    if hod_email:
                        add_email(hod_email)
                continue

            if role == "reporting_manager":
                add_email(getattr(candidate, "reporting_manager_email", None))
                continue

            if role == "team_manager":
                add_email(getattr(candidate, "team_manager_email", None))
                continue

            # =========================
            # HR MANAGER
            # =========================
            if role == 'hr_manager':
                user = getattr(job, "assigned_by", None)
                if user and getattr(user, "role", None) == 'hr_manager':
                    add_user(user)
                else:
                    hr_managers = User.objects.filter(role='hr_manager', is_active=True) \
                        .exclude(email__isnull=True) \
                        .exclude(email="")
                    add_users(hr_managers)
                continue

            # =========================
            # ADMIN (FIXED → ALL ADMINS)
            # =========================
            if role == 'admin':
                admins = User.objects.filter(role='admin') \
                    .exclude(email__isnull=True) \
                    .exclude(email="")
                add_users(admins)
                continue

            # =========================
            # REFERRER (FIXED NAME)
            # =========================
            if role == "referrer":
                add_email(getattr(candidate, "referral_email", None))
                continue

            # =========================
            # INTERNAL TEAM (OPTIONAL)
            # =========================
            if role == "internal_team":
                # Future logic
                continue

        # Fallback: if no recipients resolved, fall back to active users with role hr_manager
        if not emails and not strict_hod_email:
            logger.info("No internal email recipients resolved for receivers %s. Falling back to active hr_manager users.", receivers)
            user = getattr(job, "assigned_by", None)
            if user and getattr(user, "role", None) == 'hr_manager':
                add_user(user)
            hr_managers = User.objects.filter(role='hr_manager', is_active=True) \
                .exclude(email__isnull=True) \
                .exclude(email="")
            add_users(hr_managers)

        # Always append emails_to_notify from the OnboardingForm if it exists.
        # This covers ALL internal milestone notifications (DOJ -15 / -7 / -2 / 0 / +5 / +7 / +30 / +45 / +90).
        if not (strict_hod_email and receivers == ["department_head"]):
            try:
                onboarding_form = getattr(candidate, 'onboarding_form', None)
                if onboarding_form:
                    raw_notify = getattr(onboarding_form, 'emails_to_notify', None) or ''
                    for addr in raw_notify.replace(';', ',').split(','):
                        addr = addr.strip()
                        if addr:
                            emails.add(addr)
            except Exception as _notify_err:
                logger.warning("Could not read emails_to_notify from onboarding_form: %s", _notify_err)

        return list(emails)

    except Exception as e:
        logger.exception(f"Error finding emails to send: {e}")
        return []

def resolve_internal_phones(candidate, receivers: list[str]) -> list[str]:
    phones = set()

    job = getattr(candidate, "job", None)
    if not job:
        logger.error(f"No job linked with candidate {candidate.id}")
        return []

    mrf = getattr(job, "mrf", None)

    def add_phone(phone):
        if phone:
            phones.add(phone)

    def add_user(user):
        if user and getattr(user, "phone", None):
            phones.add(user.phone)

    def add_users(qs):
        for user in qs:
            add_user(user)

    try:
        for role in receivers:

            # =========================
            # HR (MULTI + OLD)
            # =========================
            if role == "hr":
                add_user(getattr(job, "assigned_to_internal_hr", None))

                if hasattr(job, "assigned_internal_hrs"):
                    add_users(job.assigned_internal_hrs.all())

                continue

            # =========================
            # CONSULTANCY (MULTI + OLD)
            # =========================
            if role == "consultancy":
                if candidate.source == 'consultancy':
                    add_user(getattr(job, "assigned_to_consultancy", None))

                    if hasattr(job, "assigned_consultancies"):
                        add_users(job.assigned_consultancies.all())

                continue

            # =========================
            # DEPARTMENT HEAD
            # =========================
            if role == 'department_head':
                if mrf:
                    user = getattr(mrf, "requested_by", None)
                    if user and user.role == 'department_head':
                        add_user(user)
                continue

            # =========================
            # HR MANAGER
            # =========================
            if role == 'hr_manager':
                user = getattr(job, "assigned_by", None)
                if user and getattr(user, "role", None) == 'hr_manager':
                    add_user(user)
                else:
                    hr_managers = User.objects.filter(role='hr_manager', is_active=True) \
                        .exclude(phone__isnull=True) \
                        .exclude(phone="")
                    add_users(hr_managers)
                continue

            # =========================
            # ADMIN (FIXED)
            # =========================
            if role == 'admin':
                admins = User.objects.filter(role='admin') \
                    .exclude(phone__isnull=True) \
                    .exclude(phone="")
                add_users(admins)
                continue

            # =========================
            # REFERRER (FIXED)
            # =========================
            if role == "referrer":
                add_phone(getattr(candidate, "referral_phone", None))
                continue

        if not phones:
            user = getattr(job, "assigned_by", None)
            if user and getattr(user, "role", None) == 'hr_manager':
                add_user(user)
            hr_managers = User.objects.filter(role='hr_manager', is_active=True) \
                .exclude(phone__isnull=True) \
                .exclude(phone="")
            add_users(hr_managers)

        return list(phones)

    except Exception as e:
        logger.exception(f"Error finding phones to send: {e}")
        return []

def notify_internal(candidate: Any, stage: str, cc: list = None) -> bool:
    if cc is None:
        cc = []
    # Private Job Check: No automated communications for private records
    try:
        if hasattr(candidate, 'job') and candidate.job and candidate.job.is_private:
            logger.info("Skipping internal notification for private job: %s (stage=%s)", 
                        candidate.job.id, stage)
            return True
    except Exception as e:
        logger.error("Error checking privacy status in notify_internal: %s", e)

    # For candidates who have already joined, onboarding initiation reminder should not be sent
    if stage == "onboarding_initiation_reminder" and (getattr(candidate, 'status', None) or '').strip().lower() == "joined":
        logger.info("Skipping onboarding_initiation_reminder for joined candidate %s",
                    getattr(candidate, 'candidate_name', candidate))
        return False

    stage_cfg = NOTIFY_INTERNAL_MAP[stage]
    recievers = stage_cfg['receivers']
    cc_roles = stage_cfg.get('cc_roles', [])
    raw_subject = stage_cfg['subject']
    raw_body = stage_cfg['body']
    base_sms_text = stage_cfg['sms']

    # Resolve {candidate.xxx} placeholders in subject and body
    try:
        subject = raw_subject.format(candidate=candidate)
    except Exception:
        subject = raw_subject
    try:
        body = raw_body.format(candidate=candidate)
    except Exception:
        body = raw_body

    if not recievers:
        logger.warning("No notification recievers for stage '%s'", stage)
        return False

    strict_hod_email = stage in ONBOARDING_STRICT_HOD_EMAIL_STAGES
    to_emails = resolve_internal_emails(
        candidate,
        recievers,
        strict_hod_email=strict_hod_email,
    )
    cc_role_emails = (
        resolve_internal_emails(
            candidate,
            cc_roles,
            strict_hod_email=strict_hod_email,
        )
        if cc_roles
        else []
    )
    to_phones = resolve_internal_phones(candidate, recievers)

    if not to_emails and (not strict_hod_email or cc_roles):
        logger.info(f"No internal email recipients resolved for stage {stage}. Falling back to active hr_manager users.")
        try:
            from accounts.models import User
            hr_managers = User.objects.filter(role='hr_manager', is_active=True) \
                .exclude(email__isnull=True) \
                .exclude(email="")
            to_emails = list({u.email for u in hr_managers if u.email})
            user = getattr(getattr(candidate, "job", None), "assigned_by", None)
            if user and getattr(user, "role", None) == 'hr_manager' and getattr(user, "email", None):
                if user.email not in to_emails:
                    to_emails.append(user.email)
        except Exception as err:
            logger.error(f"Error fetching hr_manager fallback in notify_internal: {err}")

    if not to_emails:
        logger.warning(f"No internal email recipients found for stage {stage}")
        return False

    try:
        from .templates import NOTIFY_INTERNAL_HTML_TEMPLATES

        template_base = NOTIFY_INTERNAL_HTML_TEMPLATES[stage]

        # Send ONE email for the event: first resolved address in stable order
        # is the To recipient; every other resolved recipient is CC'd.
        # This avoids sending the same message repeatedly to each person.
        from .cc_rules import normalize_single_recipient_and_cc

        ordered_to_emails = sorted(
            {str(email).strip() for email in to_emails if email and str(email).strip()},
            key=str.lower,
        )

        if not ordered_to_emails:
            logger.warning("No valid internal email recipients for stage %s", stage)
            return False

        primary_email = ordered_to_emails[0]
        feedback_link = ""

        if stage.startswith("interview_pending"):
            from onboarding.utils.interview_feedback_reminder import get_feedback_link

            round_mapping = {
                "interview_pending_1": "hr_round",
                "interview_pending_2": "technical_round",
                "interview_pending_3": "case_study_round",
                "interview_pending_final": "final_round",
                "interview_pending_management_client": "management_client_round",
            }
            if stage in round_mapping:
                feedback_link = get_feedback_link(candidate, round_mapping[stage])

        receiver_name = primary_email.split("@")[0]
        template = template_base.format(
            candidate=candidate,
            feedback_link=feedback_link,
            reciever_name=receiver_name,
            FRONTEND_URL=FRONTEND_URL,
        )

        extra_cc_emails = list(ordered_to_emails[1:])
        try:
            extra_cc_emails.extend(resolve_internal_emails(candidate, ["hr"]))
        except Exception as _hr_err:
            logger.warning(
                "Could not resolve internal HR emails for notify_internal CC: %s",
                _hr_err,
            )
        extra_cc_emails.extend(cc_role_emails)
        extra_cc_emails.extend(cc or [])

        primary_email, final_cc = normalize_single_recipient_and_cc(
            primary_email,
            extra_cc_emails,
            always_cc_hr=True,
        )

        send_email(
            to=primary_email,
            subject=subject,
            text=body,
            template=template,
            cc=final_cc,
            use_default_cc=True,
            event="onboarding_stage_update",
            email_type="internal",
            candidate=candidate,
        )

        # =========================
        # SMS (FIXED)
        # =========================
        if to_phones:
            for phone in to_phones:
                sms_text = format_notification_text(
                    base_sms_text,
                    reciever_name="User",
                    candidate=candidate,
                    FRONTEND_URL=FRONTEND_URL
                )
                send_text(to=phone, text=sms_text)

        logger.info(
            f"Internal notification sent for {candidate.candidate_name} at stage '{stage}'"
        )
        return True

    except Exception as e:
        logger.exception(f"Failed internal notification: {e}")
        return False


def resolve_welcome_work_type(candidate: Any, work_type: Optional[str] = None) -> str:
    if work_type is not None and str(work_type).strip():
        return str(work_type)
    try:
        onboarding_form = getattr(candidate, 'onboarding_form', None)
    except ObjectDoesNotExist:
        onboarding_form = None
    work_from = (getattr(onboarding_form, 'work_from', None) or '').strip()
    if work_from and work_from.lower() not in {"n/a", "na", "none", "-", "—"}:
        return work_from
    job = getattr(candidate, 'job', None)
    return (getattr(job, 'job_type', None) or 'WFO') if job else 'WFO'


def resolve_welcome_office_address(candidate: Any, default: str = "Gurugram") -> str:
    try:
        onboarding_form = getattr(candidate, 'onboarding_form', None)
    except ObjectDoesNotExist:
        onboarding_form = None
    if onboarding_form and getattr(onboarding_form, 'center_office_location', None):
        return onboarding_form.center_office_location
    try:
        from onboarding.models import ApprovalNote
        an = ApprovalNote.objects.filter(candidate=candidate, status='approved').last()
        if an and an.payload.get('mrf', {}).get('location'):
            return an.payload['mrf']['location']
    except Exception as e:
        logger.error(f"Failed to fetch location for welcome email: {e}")
    job = getattr(candidate, 'job', None)
    if job and hasattr(job, 'mrf') and getattr(job.mrf, 'location', None):
        return job.mrf.location
    return default


DEFAULT_WELCOME_POC = "Radhika Mittal (9582822161)"
DEFAULT_WELCOME_SIGNOFF = "Radhika Mittal"

_WELCOME_OFFICE_POCS = {
    "ahmedabad": ("Harshika Keswani - 7567865241", "Harshika Keswani"),
    "gurugram": ("Radhika Mittal - 9582822161", "Radhika Mittal"),
    "gurgaon": ("Radhika Mittal - 9582822161", "Radhika Mittal"),
    "noida": ("", "HR Team"),
}


def resolve_welcome_poc(location_value: Optional[str]) -> tuple[str, str]:
    """
    Return (hr_contact_details, hr_signoff_name) for a branch/city location.
    - Ahmedabad: Harshika Keswani - 7567865241
    - Gurgaon / Gurugram: Radhika Mittal - 9582822161
    - Noida: no POC currently assigned
    """
    lowered = str(location_value or "").strip().lower()
    for key, value in _WELCOME_OFFICE_POCS.items():
        if key in lowered:
            return value
    return DEFAULT_WELCOME_POC, DEFAULT_WELCOME_SIGNOFF

_WELCOME_OFFICE_ADDRESSES = {
    "indore": (
        "Indore",
        "Indore Office Add : (2nd Floor, Winway World Offices Commercial, B – 7, near Scheme 54 PU4, Scheme No 54, Indore, Madhya Pradesh 452010)",
    ),
    "gurugram": (
        "Gurugram",
        "Gurugram Office Add : (07th Floor, Gate No. 04, Ambience Island, NH 48, Gurugram, 122002)",
    ),
    "gurgaon": (
        "Gurugram",
        "Gurugram Office Add : (07th Floor, Gate No. 04, Ambience Island, NH 48, Gurugram, 122002)",
    ),
    "ahmedabad": (
        "Ahmedabad",
        "Ahmedabad Office Add : (14th Floor, 1410, West Wing, Venus Stratum, Jhansi Ki Rani, B/H GSRTC Bus Stop, Nehrunagar, Ahmedabad – 380015, Gujarat, India)",
    ),
}


def resolve_welcome_office_display(location_value: Optional[str]) -> tuple[str, str]:
    """
    Map a short city/location (e.g. 'Indore') to (city_label, full_office_address_line).
    Preserves custom/full addresses if already provided or unrecognized.
    """
    raw = str(location_value or "").strip()
    if not raw:
        return "Gurugram", _WELCOME_OFFICE_ADDRESSES["gurugram"][1]
    lowered = raw.lower()
    if lowered in _WELCOME_OFFICE_ADDRESSES:
        return _WELCOME_OFFICE_ADDRESSES[lowered]
    for key, (city_label, full_addr) in _WELCOME_OFFICE_ADDRESSES.items():
        if key in lowered:
            # If caller only passed a short label or city prefix, expand to canonical full address.
            if len(raw) <= 30:
                return city_label, full_addr
            return city_label, raw
    return raw, raw


def format_welcome_doj(joining_date: Any) -> str:
    """Format date/string like 'December 14th, 2026' (or return raw string if unparseable)."""
    from datetime import date, datetime

    if not joining_date:
        return ""
    parsed = None
    if isinstance(joining_date, datetime):
        parsed = joining_date.date()
    elif isinstance(joining_date, date):
        parsed = joining_date
    else:
        raw = str(joining_date).strip()
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                parsed = datetime.strptime(raw[:10], fmt).date()
                break
            except ValueError:
                continue
        if parsed is None:
            return raw

    day = parsed.day
    if 11 <= (day % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{parsed.strftime('%B')} {day}{suffix}, {parsed.year}"


def resolve_welcome_stage(work_type: Optional[str]) -> str:
    """Resolve welcome email template stage strictly to 'welcome_wfh' or 'welcome_wfo'."""
    normalized = re.sub(r"[\s-]+", "_", str(work_type or "").strip().upper())
    return "welcome_wfh" if normalized in {"WFH", "WORK_FROM_HOME", "HOME", "REMOTE"} else "welcome_wfo"


def send_welcome_email(candidate: Any, work_type: Optional[str] = None, reporting_time: str = "10:30 AM", office_address: Optional[str] = None, hr_contact_details: str = DEFAULT_WELCOME_POC, hr_signoff_name: str = DEFAULT_WELCOME_SIGNOFF, cc: list = None) -> bool:
    """
    Sends Welcome Email to candidate using strictly 'welcome_wfo' or 'welcome_wfh'.
    """
    resolved_work_type = resolve_welcome_work_type(candidate, work_type)
    stage = resolve_welcome_stage(resolved_work_type)
    raw_address = office_address if office_address is not None else resolve_welcome_office_address(candidate)
    office_city, formatted_office_address = resolve_welcome_office_display(raw_address)
    extra_context = {
        "reporting_time": reporting_time,
        "office_address": formatted_office_address,
        "office_city": office_city,
        "formatted_doj": format_welcome_doj(getattr(candidate, "joining_date", None)),
        "hr_contact_details": hr_contact_details,
        "hr_signoff_name": hr_signoff_name,
    }
    return notify_candidate(candidate=candidate, stage=stage, cc=cc, extra_context=extra_context)


def _resolve_candidate_photograph_url(candidate: Any) -> str:
    """
    Resolve the candidate photograph from the joining documents
    (JobApplicationDocument.photograph), not from the onboarding initiation form.
    FileField.storage.url() is used so Azure Blob Storage returns its public URL.
    """
    try:
        try:
            documents = getattr(candidate, "documents", None)
        except ObjectDoesNotExist:
            documents = None
        if documents is None:
            return ""
        photo = getattr(documents, "photograph", None)
        if not photo:
            return ""
        photo_name = (getattr(photo, "name", "") or "").lower()
        allowed_exts = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
        if photo_name and not photo_name.endswith(allowed_exts):
            logger.warning(
                "Skipping non-image candidate photograph '%s' for Day 0 welcome email.",
                photo_name,
            )
            return ""
        # Prefer the configured storage backend URL (Azure returns an absolute URL).
        try:
            url = photo.url
        except Exception:
            url = ""

        if not url:
            return ""
        if url.startswith(("http://", "https://")):
            return url
        media_url = getattr(settings, "MEDIA_URL", "/media/") or "/media/"
        if media_url.startswith(("http://", "https://")):
            return media_url.rstrip("/") + "/" + url.lstrip("/")
        base = (getattr(settings, "BACKEND_URL", None) or getattr(settings, "BASE_URL", None) or "").rstrip("/")
        if base:
            return f"{base}{media_url if media_url.startswith('/') else '/' + media_url}{url.lstrip('/')}"
        logger.warning(
            "Candidate photograph URL is relative; configure Azure media storage "
            "or BACKEND_URL so the email client can access it."
        )
        return ""
    except Exception as e:
        logger.warning("Could not resolve candidate photograph URL: %s", e)
        return ""


def send_day0_candidate_welcome_email(candidate: Any, cc: list = None) -> bool:
    """
    Day 0 welcome email (new template only). Includes candidate photo when present.
    Always CCs kall@knowcraft.in. Uses resolve_candidate_outbound_email (work email on Day 0).
    """
    designation = "Team Member"
    try:
        job = getattr(candidate, "job", None)
        if job is not None:
            desig_obj = getattr(job, "designation", None)
            if desig_obj is not None:
                designation = getattr(desig_obj, "name", None) or str(desig_obj) or designation
            dept_obj = getattr(job, "department", None)
            if dept_obj is not None:
                dept_name = getattr(dept_obj, "name", None) or str(dept_obj)
                if dept_name:
                    designation = f"{designation} - {dept_name}"
    except Exception:
        pass
    try:
        annexures = getattr(candidate, "salary_annexures", None)
        if annexures is not None:
            latest = annexures.order_by("-created_at").first() if hasattr(annexures, "order_by") else None
            if latest and getattr(latest, "designation", None):
                designation = latest.designation
    except Exception:
        pass

    current_employer = (getattr(candidate, "current_employer", None) or "").strip()
    education = getattr(candidate, "education", None) or []
    edu_bits = []
    if isinstance(education, list):
        for item in education[:2]:
            if isinstance(item, dict):
                degree = item.get("degree") or item.get("qualification") or item.get("name") or ""
                inst = item.get("institute") or item.get("institution") or item.get("university") or ""
                if degree and inst:
                    edu_bits.append(f"{degree} from {inst}")
                elif degree or inst:
                    edu_bits.append(degree or inst)
            elif isinstance(item, str) and item.strip():
                edu_bits.append(item.strip())
    # Determine pronouns from onboarding_form.gender when available
    gender = ""
    try:
        form = getattr(candidate, "onboarding_form", None)
        gender = (getattr(form, "gender", None) or "").strip().lower()
    except ObjectDoesNotExist:
        pass
    if gender == "male":
        subject_pronoun, reach_pronoun, object_pronoun = "He", "He", "him"
    elif gender == "female":
        subject_pronoun, reach_pronoun, object_pronoun = "She", "She", "her"
    else:
        subject_pronoun, reach_pronoun, object_pronoun = "He/She", "He/She", "them"

    experience_parts = []
    if current_employer:
        experience_parts.append(f"previously worked at <strong>{current_employer}</strong>")
    if edu_bits:
        experience_parts.append(f"holds <strong>{' and '.join(edu_bits)}</strong>")
    experience_line = (
        f"{subject_pronoun} " + " and ".join(experience_parts) + "."
        if experience_parts
        else "We are excited to have them join the Knowcraft family."
    )

    location = (getattr(candidate, "location", None) or "").strip()
    if location:
        personal_line = f"{subject_pronoun.lower()} is based out of <strong>{location}</strong>."
        location_line = f" and is based out of <strong>{location}</strong>."
    else:
        personal_line = "we look forward to the skills and enthusiasm they bring."
        location_line = "."

    work_email = (
        (getattr(candidate, "work_email", None) or "").strip()
        or (getattr(candidate, "candidate_email", None) or "").strip()
        or "—"
    )

    photo_url = _resolve_candidate_photograph_url(candidate)
    if photo_url:
        candidate_photo_block = (
            '<table role="presentation" border="0" cellpadding="0" cellspacing="0" '
            'style="border-collapse:collapse;margin:0;border:3px solid #000000;'
            'box-shadow:2px 3px 6px rgba(0,0,0,0.22);background-color:#ffffff;">'
            '<tr><td style="padding:0;line-height:0;font-size:0;">'
            f'<img src="{photo_url}" alt="{getattr(candidate, "candidate_name", "Candidate")}" '
            'width="84" height="100" '
            'style="display:block;width:84px;height:100px;object-fit:cover;'
            'object-position:top center;border:0;outline:none;text-decoration:none;">'
            '</td></tr></table>'
        )
    else:
        candidate_photo_block = (
            '<table role="presentation" border="0" cellpadding="0" cellspacing="0" '
            'style="border-collapse:collapse;margin:0;border:3px solid #000000;'
            'background-color:#f1f5f9;">'
            '<tr><td width="84" height="100" align="center" valign="middle" '
            'style="width:84px;height:100px;text-align:center;vertical-align:middle;'
            'color:#64748b;font-family:Arial,Helvetica,sans-serif;font-size:12px;">Photo</td></tr></table>'
        )

    extra_context = {
        "designation": designation,
        "experience_line": experience_line,
        "personal_line": personal_line,
        "location_line": location_line,
        "reach_pronoun": reach_pronoun,
        "object_pronoun": object_pronoun,
        "work_email": work_email,
        "candidate_photo_block": candidate_photo_block,
        "candidate_photo_url": photo_url,
    }

    final_cc = list(cc or [])
    kall = "k-all@knowcraft.in"
    if kall.lower() not in {c.lower() for c in final_cc if c}:
        final_cc.append(kall)

    return notify_candidate(
        candidate=candidate,
        stage="day0_candidate_welcome",
        cc=final_cc,
        extra_context=extra_context,
    )


def send_document_signoff_email(candidate: Any, cc: list = None) -> bool:
    """
    Sends Onboarding Document Review & Sign-Off Email to candidate.
    """
    return notify_candidate(candidate=candidate, stage="document_signoff", cc=cc)

def trigger_feedback_email(candidate: Any, feedback_type: str):
    """
    Creates/fetches CandidateExperienceFeedback, sends a separate feedback email,
    and schedules a 24-hour reminder task if feedback remains unsubmitted.
    """
    from dashboard.models import CandidateExperienceFeedback
    from scheduler.services import TaskScheduler
    
    try:
        feedback_link = f"{FRONTEND_URL}/candidate/feedback/{candidate.id}"
        
        fb, _ = CandidateExperienceFeedback.objects.get_or_create(
            application=candidate,
            defaults={
                'feedback_type': feedback_type,
                'is_submitted': False,
            }
        )
        
        logger.info("Triggering separate feedback email for %s (type=%s)", candidate.candidate_email, feedback_type)
        
        sent = notify_candidate(candidate, 'candidate_feedback', cc=[], feedback_link=feedback_link)
        if sent:
            try:
                TaskScheduler.schedule(
                    task_type="candidate_feedback_reminder",
                    task_kwargs={"feedback_id": str(fb.id)},
                    delay_seconds=86400,  # 24 hours
                )
            except Exception as sched_err:
                logger.error("Failed to schedule feedback reminder for candidate %s: %s", candidate.id, sched_err)
        return sent
    except Exception as e:
        logger.exception("Failed to trigger feedback email for %s: %s", candidate.candidate_email, e)
        return False


def candidate_feedback_reminder_task(feedback_id: str = None):
    """
    Task handler: Sends a reminder email for unsubmitted CandidateExperienceFeedback after 24 hours.
    If feedback_id is provided, checks that specific record; otherwise checks all unsubmitted records created > 24 hours ago.
    """
    from dashboard.models import CandidateExperienceFeedback
    from django.utils import timezone
    from datetime import timedelta

    now = timezone.now()
    if feedback_id:
        qs = CandidateExperienceFeedback.objects.filter(id=feedback_id, is_submitted=False, reminder_sent_at__isnull=True)
    else:
        cutoff = now - timedelta(hours=24)
        qs = CandidateExperienceFeedback.objects.filter(is_submitted=False, reminder_sent_at__isnull=True, created_at__lte=cutoff)

    for fb in qs.select_related('application'):
        candidate = fb.application
        if not candidate or not getattr(candidate, 'candidate_email', None):
            continue
        
        feedback_link = f"{FRONTEND_URL}/candidate/feedback/{candidate.id}"
        logger.info("Sending 24h feedback reminder to %s", candidate.candidate_email)
        sent = notify_candidate(candidate, 'candidate_feedback_reminder', cc=[], feedback_link=feedback_link)
        if sent:
            fb.reminder_sent_at = now
            fb.save(update_fields=['reminder_sent_at'])


DEFAULT_HANDBOOK_ATTACHMENTS = {
    "hr_handbook": "https://hireprostorage.blob.core.windows.net/media/4.1 Attachment-Handbook 2026.pdf",
    "culture_values": "https://hireprostorage.blob.core.windows.net/media/4.2 Attachment-Culture and Values Handbook.pdf",
    "chatbot_manual": "https://hireprostorage.blob.core.windows.net/media/4.4. Attachment-Knowcraft Chatbot.pdf",
    "posh_policy": "https://hireprostorage.blob.core.windows.net/media/4.3 Email Body-POSH.jpg",
}


def send_hr_handbook_email(candidate: Any, attachment: Any = None, cc: list = None) -> bool:
    """
    Sends HR Handbook Email with attachment to candidate's work email.
    """
    attachment = attachment or DEFAULT_HANDBOOK_ATTACHMENTS["hr_handbook"]
    extra_context = {
        "attachments": [attachment] if not isinstance(attachment, list) else attachment
    }
    return notify_candidate(candidate=candidate, stage="hr_handbook", cc=cc, extra_context=extra_context)


def send_culture_values_email(candidate: Any, attachment: Any = None, cc: list = None) -> bool:
    """
    Sends Culture and Values Handbook Email with attachment to candidate's work email.
    """
    attachment = attachment or DEFAULT_HANDBOOK_ATTACHMENTS["culture_values"]
    extra_context = {
        "attachments": [attachment] if not isinstance(attachment, list) else attachment
    }
    return notify_candidate(candidate=candidate, stage="culture_values", cc=cc, extra_context=extra_context)


def send_chatbot_manual_email(candidate: Any, attachment: Any = None, cc: list = None) -> bool:
    """
    Sends HR Buddy Chatbot User Manual Email with attachment to candidate's work email.
    """
    attachment = attachment or DEFAULT_HANDBOOK_ATTACHMENTS["chatbot_manual"]
    extra_context = {
        "attachments": [attachment] if not isinstance(attachment, list) else attachment
    }
    return notify_candidate(candidate=candidate, stage="chatbot_manual", cc=cc, extra_context=extra_context)


def send_kai_mascot_email(candidate: Any, cc: list = None) -> bool:
    """
    Sends KAI Happiness Mascot check-in notification email to candidate's work email.
    """
    return notify_candidate(candidate=candidate, stage="kai_mascot", cc=cc)


def send_posh_policy_email(candidate: Any, attachment: Any = None, cc: list = None) -> bool:
    """
    Sends POSH Policy Email with attachment to candidate's work email.
    """
    attachment = attachment or DEFAULT_HANDBOOK_ATTACHMENTS["posh_policy"]
    extra_context = {
        "attachments": [attachment] if not isinstance(attachment, list) else attachment
    }
    return notify_candidate(candidate=candidate, stage="posh_policy", cc=cc, extra_context=extra_context)


def send_post_welcome_handbooks_and_policies(candidate: Any, attachments_dict: dict = None, cc: list = None) -> dict:
    """
    Dispatches all post-welcome email templates (HR Handbook, Culture & Values, Chatbot Manual, KAI Mascot, POSH Policy)
    to the candidate's work email with their respective attachments.
    """
    attachments_dict = attachments_dict or {}
    results = {}
    
    results["hr_handbook"] = send_hr_handbook_email(candidate, attachment=attachments_dict.get("hr_handbook"), cc=cc)
    results["culture_values"] = send_culture_values_email(candidate, attachment=attachments_dict.get("culture_values"), cc=cc)
    results["chatbot_manual"] = send_chatbot_manual_email(candidate, attachment=attachments_dict.get("chatbot_manual"), cc=cc)
    results["kai_mascot"] = send_kai_mascot_email(candidate, cc=cc)
    results["posh_policy"] = send_posh_policy_email(candidate, attachment=attachments_dict.get("posh_policy"), cc=cc)
    
    return results
