# views.py
from onboarding.utils import docs_reupload
from django.db.models import FileField
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status,permissions
from rest_framework.pagination import PageNumberPagination
from rest_framework.decorators import action
from django.shortcuts import get_object_or_404
from django.template import Template, Context
from django.db.models import Exists, OuterRef, Q
from .models import (
    JobApplicationDocument, ApprovalNote, SalaryAnnexure, SalaryAnnexureHistory,
    SalaryComponent, EmailLog, WhatsAppLog, OnboardingTask, OnboardingTaskList,
    DocumentEsignTask, OfferDocument, OfferLetterHistory,
)
from onboarding.utils.engine import automation_engine
from .utils.sender import send_email,send_text,send_document
from .serializers import (
    JobApplicationDocumentSerializer,
    SalaryAnnexureSerializer,
    SalaryAnnexureHistorySerializer,
    OfferDocumentSerializer,
    OfferLetterHistorySerializer,
    EmailLogSerializer,
    WhatsAppLogSerializer,
    OnboardingTaskListSerializer,
    OnboardingTaskSerializer,
    DocumentEsignTaskSerializer
)
import logging
from jobs.models import JobApplication, Job
from rest_framework.viewsets import ModelViewSet,ReadOnlyModelViewSet

from .utils.annexure_history import log_salary_annexure_history, log_offer_letter_history
from .utils.send_annexure import (
    send_salary_annexure_email,
    build_candidate_annexure_portal_url,
    send_candidate_annexure_portal_email,
    send_hr_annexure_decision_email,
)
from accounts.models import User
from django.conf import settings
from dateutil import parser
from django.utils import timezone
from bgv.models import CandidateBGV
logger = logging.getLogger(__name__)

FRONTEND_URL = getattr(settings,"FRONTEND_URL")


def _is_active_zoho_offer(existing_offer, annexure=None):
    """
    Return True only when an existing OfferDocument represents an active/valid
    Zoho Sign offer for the current annexure. Terminal, blank-ID, or stale
    pre-revision offers do not block dispatching a new offer letter.
    """
    if existing_offer is None:
        return False

    zoho_doc_id = getattr(existing_offer, "zoho_document_id", None)
    if not isinstance(zoho_doc_id, str) or not zoho_doc_id.strip():
        return False

    raw_status = getattr(existing_offer, "status", None)
    offer_status = raw_status.lower() if isinstance(raw_status, str) and raw_status else "sent"
    if offer_status not in {"sent", "viewed", "signed", "completed"}:
        return False

    if annexure is not None:
        from datetime import datetime
        offer_ts = getattr(existing_offer, "sent_at", None) or getattr(existing_offer, "created_at", None)
        annexure_updated = getattr(annexure, "updated_at", None) or getattr(annexure, "created_at", None)
        if (
            isinstance(offer_ts, datetime)
            and isinstance(annexure_updated, datetime)
            and annexure_updated > offer_ts
        ):
            return False

    return True


def _request_payload(request):
    """Return parsed dict payload from DRF Request or raw Django WSGIRequest."""
    data = getattr(request, "data", None)
    if data is not None:
        return data
    try:
        import json

        raw = getattr(request, "body", b"") or b""
        if raw:
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
    return getattr(request, "POST", {}) or {}


_ANNEXURE_NOTES_SHORTHAND_KEYS = (
    "custom_annexure_notes",
    "main_notes",
    "annexure_notes",
    "fbp_notes",
    "extra_notes",
    "separation_note",
    "notes",
)


_OFFER_EDITABLE_FIELDS = (
    "candidate_name",
    "salutation",
    "candidate_email",
    "candidate_address",
    "offer_date",
    "joining_date",
    "designation",
    "department",
    "branch_location",
    "branch_address",
    "registered_office_address",
    "variant",
    "probation_period",
    "probation_words",
    "notice_period_probation",
    "notice_period_confirmation",
    "reporting_time",
    "working_hours_text",
    "joining_bonus",
    "salary_breakdown",
    "offered_ctc",
    "notes",
    "custom_annexure_notes",
)


def _is_truthy(val):
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    return str(val).strip().lower() in ("1", "true", "yes", "y", "on")


_POST_JOINED_LOCKED_STATUSES = (
    "joined",
    "terminated_bgv",
    "terminated_misconduct",
    "terminated_other",
)


def _is_candidate_joined(application) -> bool:
    return (getattr(application, "status", None) or "").strip().lower() in _POST_JOINED_LOCKED_STATUSES


def _dispatch_annexure_to_candidate_portal(annexure, acting_user=None):
    """
    Generate/rotate secure candidate portal token, store latest Salary Annexure PDF,
    transition application to salary_annexure_review, and email candidate portal link.
    """
    import secrets
    from .utils.zoho_sign import send_salary_annexure_v2_zoho

    app = annexure.job_application
    previous_status = annexure.status
    token = secrets.token_urlsafe(24)
    annexure.candidate_portal_token = token
    annexure.candidate_portal_sent_at = timezone.now()
    annexure.status = "sent"
    annexure.rejection_reason = ""
    annexure.updated_at = timezone.now()
    annexure.save(update_fields=[
        "candidate_portal_token",
        "candidate_portal_sent_at",
        "status",
        "rejection_reason",
        "updated_at",
    ])

    if app.status == "salary_annexure_review":
        ok, reason = True, None
    else:
        ok, reason = automation_engine(app, app.status, "salary_annexure_review")

    if not ok:
        annexure.status = previous_status
        annexure.save(update_fields=["status"])
        return False, reason, None, None

    pdf_result = send_salary_annexure_v2_zoho(app, annexure)
    portal_url = build_candidate_annexure_portal_url(token)
    log_salary_annexure_history(
        annexure,
        action="sent",
        user=acting_user,
        remarks=f"Sent to candidate portal (v{(getattr(annexure, 'revision_count', 0) or 0) + 1})",
    )
    send_candidate_annexure_portal_email(annexure, portal_url, requested_by=acting_user)
    return True, None, portal_url, pdf_result


def _extract_offer_fields_payload(raw_data):
    """Collect all editable Offer Letter fields from nested `offer_fields` or top-level body."""
    from .utils.pdf_maker import _OFFER_SALARY_COMPONENT_KEYS, normalize_custom_annexure_notes

    if not isinstance(raw_data, dict):
        return {}
    merged = {}
    nested = raw_data.get("offer_fields")
    if isinstance(nested, dict):
        merged.update(nested)
    for key in (*_OFFER_EDITABLE_FIELDS, *_OFFER_SALARY_COMPONENT_KEYS):
        if key in raw_data:
            merged[key] = raw_data[key]
    for alias in ("main_notes", "annexure_notes", "fbp_notes"):
        if alias in raw_data and raw_data[alias] is not None:
            cur_notes = dict(merged.get("custom_annexure_notes") or {}) if isinstance(merged.get("custom_annexure_notes"), dict) else {}
            norm_key = "fbp_notes" if alias == "fbp_notes" else "main_notes"
            norm_val = normalize_custom_annexure_notes({norm_key: raw_data[alias]}) or {}
            cur_notes.update(norm_val)
            merged["custom_annexure_notes"] = cur_notes
    if "custom_annexure_notes" in merged and merged["custom_annexure_notes"] is not None:
        merged["custom_annexure_notes"] = normalize_custom_annexure_notes(merged["custom_annexure_notes"])
    return merged


def _build_merged_offer_fields(application, base_offer=None, incoming=None):
    """Merge default offer fields <- existing offer draft fields <- incoming edits."""
    from .utils.pdf_maker import build_default_offer_fields

    annexure = getattr(application, "salary_annexure", None)
    defaults = build_default_offer_fields(application, annexure=annexure)
    merged = dict(defaults)
    if base_offer is not None and isinstance(getattr(base_offer, "offer_fields", None), dict):
        for k, v in base_offer.offer_fields.items():
            if k == "salary_breakdown" and isinstance(v, dict):
                merged["salary_breakdown"] = {**(merged.get("salary_breakdown") or {}), **v}
            else:
                merged[k] = v
    if isinstance(incoming, dict):
        for k, v in incoming.items():
            if k == "salary_breakdown" and isinstance(v, dict):
                merged["salary_breakdown"] = {**(merged.get("salary_breakdown") or {}), **v}
            else:
                merged[k] = v
    return merged


def _save_new_offer_version(application, incoming_fields=None, user=None, base_offer=None, notes=None, action="created"):
    """Create and persist a new draft OfferDocument version and log OfferLetterHistory."""
    from django.core.files.base import ContentFile
    from django.db.models import Max
    from django.utils.text import slugify
    from .utils.pdf_maker import generate_offer_letter_pdf

    latest_ver = (
        OfferDocument.objects.filter(application=application).aggregate(m=Max("version")).get("m")
        or 0
    )
    next_ver = latest_ver + 1
    merged_fields = _build_merged_offer_fields(application, base_offer=base_offer, incoming=incoming_fields)

    offer_doc = OfferDocument(
        application=application,
        status="draft",
        version=next_ver,
        is_latest=True,
        offer_fields=merged_fields,
        notes=notes if notes is not None else merged_fields.get("notes"),
        created_by=user if getattr(user, "is_authenticated", False) else None,
        updated_by=user if getattr(user, "is_authenticated", False) else None,
    )
    try:
        cand_slug = slugify(merged_fields.get("candidate_name") or application.candidate_name or "candidate") or "candidate"
        _, pdf_bytes, _ = generate_offer_letter_pdf(
            application,
            getattr(application, "salary_annexure", None),
            extra_data=merged_fields,
        )
        offer_doc.signed_file.save(f"{cand_slug}-offer-v{next_ver}.pdf", ContentFile(pdf_bytes), save=False)
    except Exception as exc:
        logger.warning("Could not render draft PDF snapshot for offer v%s: %s", next_ver, exc)

    offer_doc.save()
    OfferDocument.objects.filter(application=application, is_latest=True).exclude(pk=offer_doc.pk).update(is_latest=False)
    log_offer_letter_history(
        offer_doc,
        action=action,
        user=user if getattr(user, "is_authenticated", False) else None,
        remarks=f"Offer Letter v{next_ver} saved as draft",
    )
    return offer_doc


def _extract_annexure_notes_extra_data(params_or_data):
    """Extract optional annexure note / bonus overrides from request body or query params."""
    if not params_or_data:
        return {}
    extra = {}
    for key in (*_ANNEXURE_NOTES_SHORTHAND_KEYS, "joining_bonus"):
        if key not in params_or_data:
            continue
        if hasattr(params_or_data, "getlist") and key in ("main_notes", "annexure_notes", "fbp_notes", "extra_notes"):
            values = params_or_data.getlist(key)
            val = values[0] if len(values) == 1 else values
        else:
            val = params_or_data.get(key)
        if val is not None:
            extra[key] = val
    return extra


def _apply_custom_notes_to_annexure(annexure, req_data):
    """
    Apply `notes`, `custom_annexure_notes`, or shorthand note lists onto a SalaryAnnexure.
    Raises ValueError on malformed payload. Returns True if any note field was present/changed.
    """
    from .utils.pdf_maker import normalize_custom_annexure_notes

    if not req_data:
        return False

    changed = False
    if req_data.get("reset") in (True, "true", "True", "1", 1):
        annexure.custom_annexure_notes = None
        annexure.notes = ""
        return True

    if "notes" in req_data:
        raw_text = req_data.get("notes")
        annexure.notes = "" if raw_text is None else str(raw_text)
        changed = True

    if "custom_annexure_notes" in req_data:
        annexure.custom_annexure_notes = normalize_custom_annexure_notes(
            req_data.get("custom_annexure_notes")
        )
        changed = True

    shorthand_keys = ("main_notes", "annexure_notes", "main", "fbp_notes", "fbp", "extra_notes", "separation_note")
    if any(k in req_data for k in shorthand_keys):
        existing_notes = getattr(annexure, "custom_annexure_notes", None)
        current = dict(existing_notes) if isinstance(existing_notes, dict) else {}
        incoming_non_null = {k: req_data[k] for k in shorthand_keys if k in req_data and req_data[k] is not None}
        if incoming_non_null:
            merged_patch = normalize_custom_annexure_notes(incoming_non_null) or {}
            current.update(merged_patch)
        # Allow explicit None per section to revert just that section back to default
        if any(k in req_data and req_data[k] is None for k in ("main_notes", "annexure_notes", "main")):
            current.pop("main_notes", None)
        if any(k in req_data and req_data[k] is None for k in ("fbp_notes", "fbp")):
            current.pop("fbp_notes", None)
        if "extra_notes" in req_data and req_data["extra_notes"] is None:
            current.pop("extra_notes", None)
        if "separation_note" in req_data and req_data["separation_note"] is None:
            current.pop("separation_note", None)
        annexure.custom_annexure_notes = current or None
        changed = True

    return changed


def _dispatch_offer_after_annexure_approval(app, annexure=None, branch_address=None, reconfirmed_joining_date=None):
    """Ensure an offer letter is sent through Zoho Sign once an annexure is approved."""
    existing_zoho_offer = (
        OfferDocument.objects.filter(
            application=app,
            zoho_document_id__isnull=False,
        )
        .order_by("-created_at")
        .first()
    )
    branch_override = (branch_address or "").strip() or None
    if not branch_override and _is_active_zoho_offer(existing_zoho_offer, annexure=annexure):
        return (
            {
                "status": "success",
                "mode": "zoho_template",
                "document_id": existing_zoho_offer.zoho_document_id,
                "offer_document_id": str(existing_zoho_offer.id),
                "already_sent": True,
            },
            existing_zoho_offer,
            None,
        )

    from .utils.zoho_sign import ZohoSignDispatchError, recall_zoho_offer, send_offer_letter_v2_zoho
    if branch_override and _is_active_zoho_offer(existing_zoho_offer, annexure=annexure):
        try:
            recall_zoho_offer(existing_zoho_offer)
        except Exception:
            pass

    dispatch_kwargs = {"zoho_only": True}
    if branch_override:
        dispatch_kwargs["branch_address"] = branch_override
    if reconfirmed_joining_date:
        dispatch_kwargs["reconfirmed_joining_date"] = reconfirmed_joining_date

    try:
        offer_result = send_offer_letter_v2_zoho(app, **dispatch_kwargs)
        return offer_result, None, None
    except ZohoSignDispatchError as exc:
        logger.exception(
            "Could not dispatch offer letter to Zoho Sign after annexure approval for application %s",
            app.id,
        )
        return None, None, str(exc)

class UpdatestatusAPI(APIView):
    permission_classes = [permissions.AllowAny] 
    def post(self, request, id):

        new_status = request.data.get("status") or request.POST.get("status")
        rejection_reason = request.data.get("rejection_reason") or request.POST.get("rejection_reason") or ""
        bgv_termination_reason = request.data.get("bgv_termination_reason") or request.POST.get("bgv_termination_reason") or ""

        try:
            application = JobApplication.objects.get(id=id)
        except JobApplication.DoesNotExist:
            return Response({"error": "Job Application not found"}, status=404)

        old_status = application.status

        logger.info(f"[status] {application.candidate_name}: {old_status} → {new_status}")

        ok,reason = automation_engine(application, old_status, new_status)
        if ok:
            from slots.models import Interviewer
            interviewer_email,interviewer = None,None
            if application.status == 'shortlisted':
                if application.job.mrf.interviewer_email_1:
                    interviewer_email = application.job.mrf.interviewer_email_1
                elif application.job.mrf.interviewer_email_2:
                    interviewer_email = application.job.mrf.interviewer_email_2
                elif application.job.mrf.interviewer_email_3:
                    interviewer_email = application.job.mrf.interviewer_email_3
                elif application.job.mrf.interviewer_email_final:
                    interviewer_email = application.job.mrf.interviewer_email_final
            elif application.status == "interview_next_2":
                interviewer_email = application.job.mrf.interviewer_email_2
            elif application.status == "interview_next_3":
                interviewer_email = application.job.mrf.interviewer_email_3
            elif application.status == "interview_next_final":
                interviewer_email = application.job.mrf.interviewer_email_final
            elif application.status == "interview_next_management_client":
                interviewer_email = application.job.mrf.interviewer_email_management_client
            if interviewer_email:
                # interviewer = Interviewer.objects.filter(email=interviewer_email).first()
                name = interviewer_email.split("@")[0].replace(".", " ").title()
                # Ensure interviewer exists → auto-create if not found
                interviewer, created = Interviewer.objects.get_or_create(
                    email=interviewer_email,
                    defaults={"name": name}
                )
            if interviewer:
                interviewer_id = interviewer.id
                application.slot_link = f"{FRONTEND_URL}/api/slots/available/?candidate_id={application.id}&interviewer_id={interviewer_id}"
                application.inperson_link = f"{FRONTEND_URL}/api/inperson/interview/?candidate_id={application.id}&interviewer_id={interviewer_id}"
            else:
                interviewer_id = None
                application.slot_link = ""
                application.inperson_link = ""
            if application.status in ["rejected", "backed_out"] and rejection_reason:
                if request.user:
                    application.rejected_by = request.user
                    application.rejected_at = timezone.now()
                application.rejection_reason = rejection_reason
            if application.status in ["terminated_bgv"] and bgv_termination_reason:
                if request.user:
                    application.rejected_by = request.user
                    application.rejected_at = timezone.now()
                application.bgv_termination_reason = bgv_termination_reason
            application.save()
            # No auto Zoho / offer dispatch on approved_annexure.
            # Use Offer Letter V2 APIs (draft + send_offer) after candidate approval.
            if new_status == "approved_annexure":
                annexure = getattr(application, "salary_annexure", None)
                auth_user = (
                    request.user
                    if getattr(request, "user", None) and getattr(request.user, "is_authenticated", False)
                    else None
                )
                if annexure is None:
                    # Legacy manual-upload flow (no SalaryAnnexure record): advance to offer_pending
                    # only when the salary annexure file is uploaded in joining documents.
                    # New v2 flow is unaffected.
                    docs = getattr(application, "documents", None)
                    if docs and getattr(docs, "salary_annexure", None):
                        automation_engine(application, application.status, "offer_pending")
                elif annexure.status in ["draft", "sent", "rejected"]:
                    annexure.status = "approved"
                    if auth_user is not None:
                        annexure.reviewed_by = auth_user
                        annexure.save(update_fields=["status", "reviewed_by"])
                    else:
                        annexure.save(update_fields=["status"])
                    log_salary_annexure_history(
                        annexure,
                        action="approved",
                        user=auth_user,
                        remarks="Status set to approved; offer not auto-sent",
                    )
            payload = {
                "success": ok,
                "status": application.status,
                "offer_sent": False,
                "message": "Use Offer Letter V2 APIs to create and send the offer.",
            }
            return Response(payload)
        else:
            return Response({"error": reason}, status=400)

class RevertRejectionAPI(APIView):
    permission_classes = [permissions.AllowAny] 
    def post(self, request, id):
        try:
            application = JobApplication.objects.get(id=id)
        except JobApplication.DoesNotExist:
            return Response({"error": "Job Application not found"}, status=404)

        old_status = application.status
        round_name = application.round_name
        comment = request.data.get("comment", "")  # New optional comment field
        
        # We only allow reverting from terminal rejection states
        from onboarding.utils.stage_transition_rules import ALLOWED_TRANSITIONS
        
        rejection_states = [
            "duplicate_rejected", "interview_rejected_1", "interview_rejected_2", 
            "interview_rejected_3", "interview_rejected_final", 
            "interview_rejected_management_client", "approval_rejected", 
            "offer_rejected", "rejected"
        ]
        
        if old_status not in rejection_states:
            return Response({"error": f"Candidate is in '{old_status}', which is not a revertible rejected state."}, status=400)
        
        allowed_next = ALLOWED_TRANSITIONS.get(old_status, [])
        if not allowed_next:
            return Response({"error": f"No revert status defined for '{old_status}'."}, status=400)
            
        # ── Smart next-round detection ────────────────────────────────────────
        # For interview rejections, determine the correct next stage by checking
        # which rounds are actually configured in the MRF (i.e. have an interviewer).
        mrf = application.job.mrf
        new_status = allowed_next[0]  # safe default

        if old_status == "interview_rejected_1":
            # Rejected after HR round → try Technical, then Case Study, then Final
            if mrf.interviewer_email_2:
                new_status = "interview_next_2"
                round_name = 'technical_round'
            elif mrf.interviewer_email_3:
                new_status = "interview_next_3"
                round_name = 'case_study_round'
            elif mrf.interviewer_email_final:
                new_status = "interview_next_final"
                round_name = 'final_round'
            else:
                new_status = "selected"

        elif old_status == "interview_rejected_2":
            # Rejected after Technical round → check Case Study, then Final
            if mrf.interviewer_email_3:
                new_status = "interview_next_3"        # case study is configured
                round_name = 'case_study_round'
            elif mrf.interviewer_email_final:
                new_status = "interview_next_final"    # skip straight to final
                round_name = 'final_round'
            else:
                new_status = "selected"

        elif old_status == "interview_rejected_3":
            # Rejected after Case Study round → check Final round
            if mrf.interviewer_email_final:
                new_status = "interview_next_final"
                round_name = 'final_round'
            else:
                new_status = "selected"

        elif old_status in ("interview_rejected_final", "interview_rejected_management_client"):
            # No further interview round after Final / Management-Client
            new_status = "selected"
        # ─────────────────────────────────────────────────────────────────────

        logger.info(f"[Revert Rejection] {application.candidate_name}: {old_status} → {new_status}")

        ok, reason = automation_engine(application, old_status, new_status)
        if ok:
            from slots.models import Interviewer
            interviewer_email, interviewer = None, None

            # Resolve the interviewer for the new stage
            stage_email_map = {
                "shortlisted":                      (mrf.interviewer_email_1 or mrf.interviewer_email_2
                                                     or mrf.interviewer_email_3 or mrf.interviewer_email_final),
                "interview_next_2":                 mrf.interviewer_email_2,
                "interview_next_3":                 mrf.interviewer_email_3,
                "interview_next_final":             mrf.interviewer_email_final,
                "interview_next_management_client": mrf.interviewer_email_management_client,
            }
            interviewer_email = stage_email_map.get(application.status)

            if interviewer_email:
                name = interviewer_email.split("@")[0].replace(".", " ").title()
                interviewer, _ = Interviewer.objects.get_or_create(
                    email=interviewer_email,
                    defaults={"name": name}
                )
            if interviewer:
                interviewer_id = interviewer.id
                # Validate candidate email before generating online interview booking link
                if not application.candidate_email or not application.candidate_email.strip() or application.candidate_email.strip().lower() == 'unknown':
                    return Response(
                        {
                            "error": "Candidate email is required for scheduling an online interview. "
                                     "Please update the candidate's email and try again."
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                application.slot_link = (
                    f"{FRONTEND_URL}/api/slots/available/"
                    f"?candidate_id={application.id}&interviewer_id={interviewer_id}"
                )
                application.inperson_link = (
                    f"{FRONTEND_URL}/api/inperson/interview/"
                    f"?candidate_id={application.id}&interviewer_id={interviewer_id}"
                )
                application.round_name = round_name
            else:
                application.slot_link = ""
                application.inperson_link = ""
            
            if comment:
                application.revert_comment = comment
            
            application.save()
            return Response({
                "success": ok,
                "status": application.status,
                "slot_link": application.slot_link or None,
                "inperson_link": application.inperson_link or None,
                "book_interview_link": application.slot_link or None,
            })
        else:
            return Response({"error": reason}, status=400)


# class JobCreateAPIView(APIView):
#     permission_classes = [permissions.AllowAny] 
#     def post(self, request):
#         serializer = JobCreateSerializer(data=request.data)
        
#         if serializer.is_valid():
#             job = serializer.save()
#             return Response({
#                 "status": True,
#                 "message": "Job created successfully",
#                 "data": serializer.data
#             }, status=status.HTTP_201_CREATED)
        
#         return Response({
#             "status": False,
#             "errors": serializer.errors
#         }, status=status.HTTP_400_BAD_REQUEST)
    
# class CreateCandidateAPIView(APIView):
#     permission_classes = [permissions.AllowAny] 
#     def post(self, request):
#         serializer = CandidateSerializer(data=request.data)
#         if serializer.is_valid():
#             candidate = serializer.save()
#             return Response({
#                 "success": True,
#                 "message": "Candidate created successfully",
#                 "data": CandidateSerializer(candidate).data
#             }, status=status.HTTP_201_CREATED)
#         return Response({
#             "success": False,
#             "errors": serializer.errors
#         }, status=status.HTTP_400_BAD_REQUEST)
def is_section_complete(docs, section):
    """
    Section is complete if status == approved
    """
    return getattr(docs, f"{section}_status") == "approved"

def is_section_unclear(docs, section):
    """
    Section is unclear if status == unclear
    """
    return getattr(docs, f"{section}_status") == "unclear"

def is_section_incomplete(docs, section):
    """
    Section is incomplete if status == incomplete
    """
    return getattr(docs, f"{section}_status") == "incomplete"


REQUIRED_SECTIONS = {
    "salary_docs": ["salary"],
    "resignation_docs": ["resignation"],
    "joining_docs": ["personal", "education", "experience"],
}

def evaluate_documents(application):
    docs = application.documents

    # # Salary stage
    # if application.status in ["salary_docs_uploaded","hr_review_docs","salary_docs_unclear","salary_docs_incomplete"]:
    #     if is_section_unclear(docs,"salary"):
    #         automation_engine(application, application.status, "salary_docs_unclear")
    #     elif is_section_incomplete(docs,"salary"):
    #         automation_engine(application, application.status, "salary_docs_incomplete")
    #     elif is_section_complete(docs, "salary"):
    #         automation_engine(application, application.status, "hr_review_ok")

    # # Resignation stage
    # elif application.status in ["resignation_uploaded","resignation_review","resignation_incomplete","resignation_unclear"]:
    #     if is_section_unclear(docs,"resignation"):
    #         automation_engine(application, application.status, "resignation_unclear")
    #     elif is_section_incomplete(docs,"resignation"):
    #         automation_engine(application, application.status, "resignation_incomplete")
    #     elif is_section_complete(docs, "resignation"):
    #         automation_engine(application, application.status, "resignation_approved")

    # Joining documents stage
    if application.status in ["docs_uploaded","review_docs","docs_unclear","docs_incomplete"]:
        if is_section_incomplete(docs, "joining_docs"):
            ok,reason = automation_engine(application, application.status, "docs_incomplete")
            if not ok:
                print(reason)
        elif is_section_unclear(docs, "joining_docs"):
            ok,reason = automation_engine(application, application.status, "docs_unclear")
            if not ok:
                print(reason)
        elif is_section_complete(docs, "joining_docs"):
            docs.document_approved_at = timezone.now()
            docs.save()
            ok,reason = automation_engine(application, application.status, "docs_approved")
            if not ok:
                print(reason)
    elif application.status == "salary_annexure_review" and getattr(docs,'joining_docs_status') == 'approved':
            docs.annexure_approved_at = timezone.now()
            docs.save()
            # Legacy manual-upload flow: if salary_annexure is uploaded in joining_docs
            # and no v2 SalaryAnnexure record exists, advance to offer_pending.
            # New v2 flow (with SalaryAnnexure record) is completely unchanged.
            has_v2_annexure = getattr(application, "salary_annexure", None) is not None
            if not has_v2_annexure and getattr(docs, "salary_annexure", None):
                automation_engine(application, application.status, "offer_pending")
            else:
                logger.info(
                    "Joining docs approved for %s while in salary_annexure_review; "
                    "skipping auto annexure/offer dispatch.",
                    application.id,
                )
    elif application.status == "salary_annexure_review" and getattr(docs,'joining_docs_status') not in  ['approved','pending']:
            docs.annexure_rejection_at = timezone.now()
            docs.save()
            automation_engine(application, application.status, "rejected_annexure")

class UploadJobApplicationDocumentAPI(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, id):
        application = get_object_or_404(JobApplication, id=id)

        docs, _ = JobApplicationDocument.objects.get_or_create(
            job_application=application
        )

        response_data = JobApplicationDocumentSerializer(docs).data

        # ✅ Add section evaluation flags
        # response_data["salary_complete"] = is_section_complete(docs, "salary")
        # response_data["salary_unclear"] = is_section_unclear(docs, "salary")
        # response_data["salary_incomplete"] = is_section_incomplete(docs, "salary")

        # response_data["resignation_complete"] = is_section_complete(docs, "resignation")
        # response_data["resignation_unclear"] = is_section_unclear(docs, "resignation")
        # response_data["resignation_incomplete"] = is_section_incomplete(docs, "resignation")

        response_data["joining_docs_complete"] = is_section_complete(docs, "joining_docs")
        response_data["joining_docs_unclear"] = is_section_unclear(docs, "joining_docs")
        response_data["joining_docs_incomplete"] = is_section_incomplete(docs, "joining_docs")
        response_data['candidate_name'] = docs.job_application.candidate_name

        return Response(response_data, status=200)

    def post(self, request, id):
        application = get_object_or_404(JobApplication, id=id)

        docs, _ = JobApplicationDocument.objects.get_or_create(
            job_application=application
        )


        # SECTION_FIELDS = {
        #     "salary": ["salary_slip_1", "salary_slip_2", "salary_slip_3", "bank_statement"],
        #     "joining_docs": {
        #     "personal": ["aadhaar", "pan", "passport", "photograph", "address_proof"],
        #     "education": [
        #         "tenth_certificate",
        #         "twelfth_certificate",
        #         "graduation_certificate",
        #         "post_graduation_certificate",
        #     ],
        #     "experience": [
        #         "experience_letter_1",
        #         "experience_letter_2",
        #         "relieving_letter",
        #     ]},
        #     "resignation": ["resignation_letter", "resignation_acceptance"],
        # }

        # for section, fields in SECTION_FIELDS.items():
        #     if getattr(docs, f"{section}_status") == "approved":
        #         for field in fields:
        #             if field in request.FILES:
        #                 return Response(
        #                     {"error": f"{section} documents already approved"},
        #                     status=400
        #                 )
        if getattr(docs,'joining_docs_status') == 'approved' and docs.created_offer_letter:
            return Response(
                {"error": f"Documents already approved!"},
                status=400
            )

        # ✅ File size validation (max 5MB to match FILE_UPLOAD_MAX_MEMORY_SIZE in settings)
        MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
        for field_name, file_obj in request.FILES.items():
            if file_obj.size > MAX_FILE_SIZE:
                return Response(
                    {
                        "error": f"File '{file_obj.name}' exceeds maximum allowed size of 5MB. "
                        "Please upload a smaller file."
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

        # 🟢 Save uploaded files
        updated = False
        for field in request.FILES:
            approved_field = f"{field}_approved"
            if hasattr(docs, field):
                # Skip file if it's already approved
                if hasattr(docs, approved_field) and getattr(docs, approved_field) and field != "salary_annexure":
                    continue
                setattr(docs, field, request.FILES[field])
                updated = True

        if not updated:
            return Response({"error": "Invalid document field"}, status=400)
        # else:
        #     if docs.job_application.job.assigned_to_internal_hr:
        #         reciever_name = docs.job_application.job.assigned_to_internal_hr.name
        #         reciever_email = docs.job_application.job.assigned_to_internal_hr.email
        #         candidate_name = docs.job_application.candidate_name
        #         template = f"""<html>
        #             <body style="font-family: Arial, sans-serif; color:#333;">
        #             <p>Hi {reciever_name},</p>
        #             <p>This is to inform you that the candidate <b>{candidate_name}</b> has re-uploaded the documents.</p>
        #             <p>You may review documents and proceed with the next steps of evaluation and onboarding.</p>
        #             <p>Please let me know if any additional information is needed.</p>
        #             <p>Review:<a href='{FRONTEND_URL}/onboarding/documents/{docs.job_application.id}'>Review Documents</a></p>
        #             <br>
        #             <p>Warm regards,<br>
        #             Team - HR <br>
        #             Knowcraft Analytics Private Limited</p>
        #             </body>
        #             </html>
        #             """
        #         send_email(to=reciever_email,template=template,subject='Documents Re-uploaded')

        docs.save()

        # if application.status == "salary_docs_pending":
        #     automation_engine(application, "salary_docs_pending", "salary_docs_uploaded")

        # elif application.status == "resignation_pending":
        #     automation_engine(application, "resignation_pending", "resignation_uploaded")

        if application.status == "docs_pending":
            automation_engine(application, "docs_pending", "docs_uploaded")

        docs.reupload_docuemnts = ''
        docs.reupload_docuemnts_list = []
        docs.save()

        return Response(
            {
                "message": "Documents uploaded successfully",
                "documents": JobApplicationDocumentSerializer(docs).data,
            },
            status=200
        )

class ReviewJobApplicationDocumentsAPI(APIView):

    def get_permissions(self):
        # if self.request.method == "POST":
        #     return [permissions.IsAuthenticated()]
        return [permissions.AllowAny()]

    def get(self, request, id):
        docs = JobApplicationDocument.objects.filter(
            job_application_id=id
        ).first()

        if not docs:
            return Response([], status=200)

        data = JobApplicationDocumentSerializer(docs).data

        # Add human-readable status display
        # data["salary_status_display"] = docs.get_salary_status_display()
        # data["resignation_status_display"] = docs.get_resignation_status_display()
        data["joining_docs_status_display"] = docs.get_joining_docs_status_display()
        data['candidate_name'] = docs.job_application.candidate_name

        return Response(data, status=200)

    def post(self, request, id):
        docs = get_object_or_404(
            JobApplicationDocument,
            job_application_id=id
        )

        # section = request.data.get("section")
        status_value = request.data.get("status")
        remarks = request.data.get("remarks")

        # if section not in [
        #     "salary", "personal", "education", "experience", "resignation","joining_docs"
        # ]:
        #     return Response({"error": "Invalid section"}, status=400)

        # 🔒 Lock rule
        if getattr(docs, "joining_docs_status") == "approved":
            return Response(
                {"error": f"Documents already approved!"},
                status=400
            )

        setattr(docs, f"joining_docs_status", status_value)
        setattr(docs, f"joining_docs_remarks", remarks)

        updates = request.data.get("documents", {})

        if not updates:
            return Response({"error": "No document review data provided"}, status=400)

        for field, approved in updates.items():
            approved_field = f"{field}_approved"
            if hasattr(docs, approved_field):
                setattr(docs, approved_field, bool(approved))

                # 🔹 Remove file if not approved
                if not approved and hasattr(docs, field):
                    file_field = getattr(docs, field)
                    if file_field:
                        file_field.delete(save=False)  # deletes from storage
                        setattr(docs, field, None)

        docs.save()

        from onboarding.utils.docs_reupload import get_pending_documents
        pending_docs,reupload_docuemnts_list = get_pending_documents(docs)
        docs.reupload_docuemnts = ' '.join(pending_docs)
        docs.reupload_docuemnts_list = reupload_docuemnts_list

        if docs.joining_docs_status == 'approved':
            docs.reupload_docuemnts = ''
            docs.reupload_docuemnts_list = [] 
        docs.save()

        # 🔁 Evaluate partial approval logic
        evaluate_documents(docs.job_application)

        return Response({
            "message": f"Documents has been updated!",
            "status": status_value,
            "documents": JobApplicationDocumentSerializer(docs).data
        })

from decimal import Decimal
from datetime import date, datetime
from uuid import UUID

def make_json_safe(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value

class SendApprovalNoteAPIView(APIView):
    """
    Sends approval note email to manager for candidate hiring
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user

        if user.role in ["hr", "hr_manager", "admin"]:
            # All HRs, HR managers, and admins can see all approval notes
            approval_notes = ApprovalNote.objects.all()

        # elif user.role == "hr":
        #     # HR sees only notes created by them
        #     approval_notes = ApprovalNote.objects.filter(Q(created_by=user) | Q(candidate__job__assigned_internal_hrs=user))

        else:
            # Default: manager sees notes assigned to them
            approval_notes = ApprovalNote.objects.filter(manager=user)

        # Apply privacy filter
        # Admins and HR managers can see ALL records (including private ones)
        if user.role not in ['admin', 'hr_manager']:
            approval_notes = approval_notes.filter(
                Q(candidate__job__isnull=True) |
                Q(candidate__job__is_private=False) |
                Q(candidate__job__is_private=True, created_by=user) |
                Q(candidate__job__is_private=True, manager=user) |
                Q(candidate__job__is_private=True, candidate__job__posted_by=user) |
                Q(candidate__job__is_private=True, candidate__job__selected_viewers=user) |
                Q(candidate__job__is_private=True, candidate__job__assigned_to_consultancy=user) |
                Q(candidate__job__is_private=True, candidate__job__assigned_to_internal_hr=user) |
                Q(candidate__job__is_private=True, candidate__job__assigned_internal_hrs=user) |
                Q(candidate__job__is_private=True, candidate__job__assigned_consultancies=user)
            )


        candidate_id = request.query_params.get("candidate_id")
        if candidate_id:
            approval_notes = approval_notes.filter(candidate_id=candidate_id)

        approver_id = request.query_params.get("approver_id")
        if approver_id:
            approval_notes = approval_notes.filter(manager_id=approver_id)

        note_status = request.query_params.get("status")
        if note_status:
            # Support both single status and comma-separated multiple statuses
            # (e.g. ?status=approval_pending,approved or ?status=approval_pending)
            if "," in note_status:
                statuses = [s.strip() for s in note_status.split(",") if s.strip()]
                approval_notes = approval_notes.filter(status__in=statuses)
            else:
                approval_notes = approval_notes.filter(status=note_status)

        date_from = request.query_params.get("date_from")
        if date_from:
            approval_notes = approval_notes.filter(created_at__date__gte=date_from)

        date_to = request.query_params.get("date_to")
        if date_to:
            approval_notes = approval_notes.filter(created_at__date__lte=date_to)

        search = request.query_params.get("search")
        if search:
            approval_notes = approval_notes.filter(
                Q(candidate__candidate_name__icontains=search) |
                Q(candidate__job__job_title__icontains=search) |
                Q(candidate__candidate_email__icontains=search) |
                Q(candidate__job__department__name__icontains=search) |
                Q(candidate__job__designation__name__icontains=search) |
                Q(manager__name__icontains=search) |
                Q(manager__email__icontains=search) |
                Q(created_by__name__icontains=search) |
                Q(created_by__email__icontains=search)
            )

        onboarding_form_exists = JobApplicationDocument.objects.filter(
            job_application_id=OuterRef("candidate_id")
        )
        approval_notes = approval_notes.select_related("candidate").annotate(
            onboarding_initiation_form_exists=Exists(onboarding_form_exists)
        ).distinct()

        class ApprovalNotePagination(PageNumberPagination):
            page_size = 30
            page_size_query_param = 'page_size'
            max_page_size = 200

        paginator = ApprovalNotePagination()
        page = paginator.paginate_queryset(approval_notes, request)
        notes_to_process = page if page is not None else approval_notes

        results = []

        for note in notes_to_process:
            can_approve = (
                note.manager == request.user
                and note.status == "approval_pending"
            )

            results.append({
                "approval_note_id": str(note.id),
                "candidate_id": str(note.candidate.id),
                "candidate_name": str(note.candidate.candidate_name),
                "can_approve": can_approve,
                "approver_id": str(note.manager.id),
                "status": note.status,
                "bgv_status":note.candidate.bgv_status,
                "bgv_status_display":note.candidate.get_bgv_status_display(),
                "status_display": note.get_status_display(),
                "joining_date": note.candidate.joining_date,
                "created_at": note.created_at,
                "data": note.payload,
                "onboarding_initiation_form_exists": note.onboarding_initiation_form_exists,
                "is_private": note.candidate.job.is_private,
                "document_upload_link": f"{FRONTEND_URL}/api/application/documents/upload/{note.candidate.id}",
                "candidate_experience_link": f"{FRONTEND_URL}/candidate/feedback/{note.candidate.id}",
                "salary_annexure_upload_link": f"{FRONTEND_URL}/upload-salary-annexure/{note.candidate.id}",
                "offer_letter_upload_link": f"{FRONTEND_URL}/review-documents/{note.candidate.id}"
            })

        if page is not None:
            response = paginator.get_paginated_response(results)
            response.data["approval_notes"] = results
            return response

        return Response(
            {
                "count": len(results),
                "approval_notes": results
            },
            status=status.HTTP_200_OK
        )

    def post(self, request):
        data = request.data  # DRF parses JSON automatically

        # --- Fetch candidate ---
        candidate = get_object_or_404(
            JobApplication,
            id=data.get("candidate_id")
        )
        approver = get_object_or_404(User,id = data.get("approver_id"))
        # --- Resolve relations ---
        mrf = candidate.job.mrf
        department = mrf.department
        designation = mrf.designation
        approver = approver or mrf.requested_by
        requested_by_name = request.user.name
        requested_by_email = request.user.email
        requested_by_role = request.user.role

        # --- HTML Template ---
        html_content = """
        <html>
    <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:Arial,Helvetica,sans-serif;">
        <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width:700px;margin:0 auto;background-color:#f4f4f7;">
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
                                <h2 style="margin:0 0 24px 0;color:#1f2937;font-size:26px;font-weight:600;">Approval Required – Candidate Hiring</h2>
                                
                                <p style="margin:0 0 18px 0;">Dear <strong>{{ approver_name }}</strong>,</p>
                                
                                <p style="margin:0 0 24px 0;">
                                    Sharing the formal approval note regarding <strong>{{ candidate_name }}</strong> shortlisted as 
                                    <strong>{{ designation }}</strong> – <strong>{{ department }}</strong>.
                                </p>
                                
                                <!-- Candidate Details Table -->
                                <h3 style="margin:28px 0 12px 0;color:#1f2937;font-size:18px;font-weight:600;">Candidate Details</h3>
                                <table border="1" cellpadding="12" cellspacing="0" width="100%" style="border-collapse:collapse;border-color:#e2e8f0;font-size:15px;">
                                    <tr style="background:#f8fafc;">
                                        <td style="width:38%;font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Name of Candidate</td>
                                        <td style="border:1px solid #e2e8f0;">{{ candidate_name }}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Designation</td>
                                        <td style="border:1px solid #e2e8f0;">{{ designation }}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Experience</td>
                                        <td style="border:1px solid #e2e8f0;">{{ experience }}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Qualification</td>
                                        <td style="border:1px solid #e2e8f0;">{{ qualification }}</td>
                                    </tr>
                                    <tr>
                                        <td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Last Organization</td>
                                        <td style="border:1px solid #e2e8f0;">{{ last_organization }}</td>
                                    </tr>
                                </table>
                                
                                <!-- Interview Rounds -->
                                <h3 style="margin:32px 0 12px 0;color:#1f2937;font-size:18px;font-weight:600;">Interview Rounds</h3>
                                <table border="1" cellpadding="12" cellspacing="0" width="100%" style="border-collapse:collapse;border-color:#e2e8f0;font-size:15px;">
                                    <tr style="background:#f8fafc;">
                                        <td colspan="2" style="font-weight:700;color:#1f2937;border:1px solid #e2e8f0;text-align:center;">Interviewers</td>
                                    </tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">HR Round</td><td style="border:1px solid #e2e8f0;">{{ hr_round_interviewer }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Technical Round</td><td style="border:1px solid #e2e8f0;">{{ tech_round_interviewer }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Case Study Round</td><td style="border:1px solid #e2e8f0;">{{ case_study_round_interviewer }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Final Round</td><td style="border:1px solid #e2e8f0;">{{ final_round_interviewer }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Management / Client Round</td><td style="border:1px solid #e2e8f0;">{{ management_client_round_interviewer }}</td></tr>
                                    
                                    <tr style="background:#f8fafc;">
                                        <td colspan="2" style="font-weight:700;color:#1f2937;border:1px solid #e2e8f0;text-align:center;">Scores</td>
                                    </tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">HR Round</td><td style="border:1px solid #e2e8f0;">{{ hr_round_score }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Technical Round</td><td style="border:1px solid #e2e8f0;">{{ tech_round_score }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Case Study Round</td><td style="border:1px solid #e2e8f0;">{{ case_study_round_score }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Final Round</td><td style="border:1px solid #e2e8f0;">{{ final_round_score }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Management / Client Round</td><td style="border:1px solid #e2e8f0;">{{ management_client_round_score }}</td></tr>
                                </table>
                                
                                <!-- Offer & Other Details -->
                                <h3 style="margin:32px 0 12px 0;color:#1f2937;font-size:18px;font-weight:600;">Offer & Other Details</h3>
                                <table border="1" cellpadding="12" cellspacing="0" width="100%" style="border-collapse:collapse;border-color:#e2e8f0;font-size:15px;">
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Current / Last Drawn CTC</td><td style="border:1px solid #e2e8f0;">{{ current_ctc }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Expected CTC</td><td style="border:1px solid #e2e8f0;">{{ expected_ctc }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">CTC to be Offered</td><td style="border:1px solid #e2e8f0;font-weight:500;">{{ offered_ctc }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Notice Period</td><td style="border:1px solid #e2e8f0;">{{ notice_period }}</td></tr>
                                    {% if notice_period_probation %}
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Notice Period (On Probation)</td><td style="border:1px solid #e2e8f0;">{{ notice_period_probation }}</td></tr>
                                    {% endif %}
                                    {% if notice_period_confirmation %}
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Notice Period (After Confirmation)</td><td style="border:1px solid #e2e8f0;">{{ notice_period_confirmation }}</td></tr>
                                    {% endif %}
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Office Location</td><td style="border:1px solid #e2e8f0;">{{ office_location }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Source</td><td style="border:1px solid #e2e8f0;">{{ source }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">MRF</td><td style="border:1px solid #e2e8f0;">{{ mrf }}</td></tr>
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">New / Replacement</td><td style="border:1px solid #e2e8f0;">{{ hiring_type }}</td></tr>
                                    {% if remarks %}
                                    <tr><td style="font-weight:600;color:#1f2937;border:1px solid #e2e8f0;">Remarks</td><td style="border:1px solid #e2e8f0;">{{ remarks }}</td></tr>
                                    {% endif %}
                                </table>
                                
                                <!-- Action -->
                                <p style="margin:32px 0 8px 0;">
                                    Request you to review the details and share your feedback, if any.
                                </p>
                                <p style="margin:0 0 30px 0;text-align:center;">
                                    <a href="{{FRONTEND_URL}}/onboarding" 
                                       style="background-color:#2563eb;color:#ffffff;padding:14px 32px;text-decoration:none;border-radius:8px;font-weight:600;font-size:16px;display:inline-block;">
                                        View Candidate Profile
                                    </a>
                                </p>
                                
                                <br>
                                <p style="margin:20px 0 6px 0;color:#555555;">Regards,</p>
                                <p style="margin:0;font-weight:700;color:#1f2937;">Team – HR</p>
                                <p style="margin:4px 0 0 0;color:#555555;font-weight:700;">Knowcraft Analytics Private Limited.</p>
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

        # --- Context ---
        context = {
            "approver_name": approver.name,
            "approver_email": approver.email,
            "requested_by_name": requested_by_name,
            "requested_by_email":requested_by_email,
            "requested_by_role":requested_by_role,

            "candidate_name": candidate.candidate_name,
            "candidate_resume_link":candidate.resume.url,
            "designation": designation.name,
            "department": department.name,

            "experience": data.get("experience") or candidate.experience_years,
            "qualification": data.get("qualification"),
            "last_organization": data.get("last_organization"),

            "hr_round_interviewer": data.get("hr_round_interviewer"),
            "tech_round_interviewer": data.get("tech_round_interviewer"),
            "case_study_round_interviewer": data.get("case_study_round_interviewer"),
            "final_round_interviewer": data.get("final_round_interviewer"),
            "management_client_round_interviewer": data.get("management_client_round_interviewer"),

            "hr_round_score": data.get("hr_round_score"),
            "tech_round_score": data.get("tech_round_score"),
            "case_study_round_score": data.get("case_study_round_score"),
            "final_round_score": data.get("final_round_score"),
            "management_client_round_score": data.get("management_client_round_score"),

            "current_ctc": data.get("current_ctc"),
            "expected_ctc": data.get("expected_ctc"),
            "offered_ctc": data.get("offered_ctc"),

            "notice_period": data.get("notice_period"),
            "notice_period_probation": (data.get("notice_period_probation") or "").strip() or "1 Month",
            "notice_period_confirmation": (data.get("notice_period_confirmation") or "").strip() or "2 Months",
            "office_location": data.get("office_location") or candidate.job.mrf.location,

            "source": data.get("source") or candidate.source,
            "mrf": mrf.mrf_name,
            "hiring_type": data.get("hiring_type"),

            "remarks": data.get("remarks"),
            "joining_date": data.get("joining_date"),
            "FRONTEND_URL": getattr(settings,'FRONTEND_URL','https://knowcrafthrms-djfkb4hseuf0adcy.centralindia-01.azurewebsites.net')
        }

        # --- Render email ---
        template = Template(html_content)
        html_rendered = template.render(Context(context))
        whatsapp_text = f"""
*Approval Required – Candidate Hiring*

Dear {context.get('approver_name')},

Sharing the formal approval note regarding the candidate shortlisted.

━━━━━━━━━━━━━━━━━━
*Candidate Details*
━━━━━━━━━━━━━━━━━━
Name: {context.get('candidate_name')}
Designation: {context.get('designation')} – {context.get('department')}
Experience: {context.get('experience')}
Qualification: {context.get('qualification')}
Last Organization: {context.get('last_organization')}

━━━━━━━━━━━━━━━━━━
*Interview Rounds – Interviewers*
━━━━━━━━━━━━━━━━━━
HR Round: {context.get('hr_round_interviewer')}
Technical Round: {context.get('tech_round_interviewer')}
Case Study Round: {context.get('case_study_round_interviewer')}
Final Round: {context.get('final_round_interviewer')}
Management / Client Round: {context.get('management_client_round_interviewer')}

━━━━━━━━━━━━━━━━━━
*Interview Scores*
━━━━━━━━━━━━━━━━━━
HR Round: {context.get('hr_round_score')}
Technical Round: {context.get('tech_round_score')}
Case Study Round: {context.get('case_study_round_score')}
Final Round: {context.get('final_round_score')}
Management / Client Round: {context.get('management_client_round_score')}

━━━━━━━━━━━━━━━━━━
*Offer & Other Details*
━━━━━━━━━━━━━━━━━━
Current / Last Drawn CTC: {context.get('current_ctc')}
Expected CTC: {context.get('expected_ctc')}
CTC to be Offered: {context.get('offered_ctc')}
Notice Period: {context.get('notice_period')}
Notice Period (On Probation): {context.get('notice_period_probation')}
Notice Period (After Confirmation): {context.get('notice_period_confirmation')}
Office Location: {context.get('office_location')}
Source: {context.get('source')}
MRF: {context.get('mrf')}
New / Replacement: {context.get('hiring_type')}
Remarks: {context.get('remarks') or 'N/A'}

━━━━━━━━━━━━━━━━━━

Please review the details and share your feedback.

View Candidate Profile:
{context.get('FRONTEND_URL')}/onboarding

Regards,
Team – HR
Knowcraft Analytics Private Limited
"""

        # --- Trigger workflow ---
        try:
            candidate.joining_date = data.get("joining_date")
            candidate.save()
            ok,reason = automation_engine(candidate, candidate.status, "approval_pending")
            if ok:
                json_safe_context = {
                    key: make_json_safe(value)
                    for key, value in context.items()
                }

                approval_note = ApprovalNote.objects.create(
                    candidate=candidate,
                    manager=approver,
                    created_by=request.user,
                    payload=json_safe_context
                )
                from .utils.resume_attachment import get_resume_attachment
                resume_attachment = get_resume_attachment(candidate)
                # --- Send email (Suppressed for private jobs) ---
                if approval_note and not candidate.job.is_private:
                    send_email(
                        subject="Approval Required – Candidate Hiring",
                        text="Approval required. Please view this email in HTML format.",
                        to=approver.email,
                        template=html_rendered,
                        attachments=[resume_attachment] if resume_attachment else None,
                        event="approval_note_sent",
                        email_type="approval",
                        candidate=candidate
                    )
                    if approver.phone:
                        send_text(to=approver.phone, text=whatsapp_text, candidate=candidate, event="approval_note_sent")
                        send_document(to=approver.phone, text="Candidate Resume", file_url=candidate.resume.url, filename=f'{candidate.candidate_name}_Resume.pdf', candidate=candidate, event="approval_note_sent")
                elif approval_note and candidate.job.is_private:
                    print(f"Skipping Approval Note notification for private job: {candidate.job.id}")

            else:
                print(reason)

        except Exception as e:
            return Response(f"Unable to send the Approval Note:{e}",status=400)

        return Response(
            {"status": "Approval note sent successfully"},
            status=status.HTTP_200_OK
        )

    def patch(self, request):
        user = request.user
        if user.role not in ['hr', 'admin', 'hr_manager']:
            return Response(
                {"detail": "Only HR or admin can update approval notes."},
                status=status.HTTP_403_FORBIDDEN
            )

        try:
            approval_note_id = request.data.get("approval_note_id")
            if not approval_note_id:
                return Response(
                    {"detail": "approval_note_id is required."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            approval_note = ApprovalNote.objects.get(id=approval_note_id)
        except ApprovalNote.DoesNotExist:
            return Response({"detail": "Approval note not found."}, status=status.HTTP_404_NOT_FOUND)

        job = approval_note.candidate.job
        if user.role not in ['admin', 'hr_manager'] and getattr(job, 'is_private', False):
            has_private_access = (
                approval_note.created_by_id == user.id
                or job.posted_by_id == user.id
                or job.assigned_to_internal_hr_id == user.id
                or job.assigned_to_consultancy_id == user.id
                or job.selected_viewers.filter(id=user.id).exists()
                or job.assigned_internal_hrs.filter(id=user.id).exists()
                or job.assigned_consultancies.filter(id=user.id).exists()
            )
            if not has_private_access:
                return Response(
                    {"detail": "You do not have permission to update this private approval note."},
                    status=status.HTTP_403_FORBIDDEN
                )

        # Allowed editable fields
        editable_fields = {
            'designation': 'designation',
            'current_ctc': 'current_ctc',
            'expected_ctc': 'expected_ctc',
            'offered_ctc': 'offered_ctc',
            'joining_date': 'joining_date',
            'notice_period': 'notice_period',
            'notice_period_probation': 'notice_period_probation',
            'notice_period_confirmation': 'notice_period_confirmation',
            'department': 'department',
            "remarks": "remarks",
            "hiring_type": "hiring_type",
            "office_location": "office_location",
        }

        data = request.data
        updated_fields = []
        current_payload = approval_note.payload or {}

        for key, payload_key in editable_fields.items():
            if key in data:
                if key == 'joining_date':
                    # Parse date safely
                    date_str = data[key]
                    try:
                        parsed_date = parser.parse(date_str).date()
                        current_payload[payload_key] = parsed_date.isoformat()
                        # Sync to JobApplication
                        approval_note.candidate.joining_date = parsed_date
                        approval_note.candidate.save()
                    except ValueError:
                        return Response(
                            {"detail": f"Invalid date format for {key}. Use YYYY-MM-DD."},
                            status=status.HTTP_400_BAD_REQUEST
                        )
                else:
                    current_payload[payload_key] = data[key]
                updated_fields.append(payload_key)

        if not updated_fields:
            return Response(
                {"detail": "No valid fields provided for update."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Update payload
        approval_note.payload = current_payload
        approval_note.updated_at = timezone.now()
        # Save only the payload and updated_at to prevent overwriting status changes
        # that were applied in the JobApplication.save() method.
        approval_note.save(update_fields=['payload', 'updated_at'])
        
        # Refresh from db so that the in-memory object reflects the new status 
        # (e.g., 'joining_pending' if it was reverted)
        approval_note.refresh_from_db()

        return Response(
            {
                "detail": "Approval note updated successfully",
                "updated_fields": updated_fields,
                "payload": approval_note.payload
            },
            status=status.HTTP_200_OK
        )

def aggregate_interview_feedback(job_application):
    feedbacks = job_application.interview_feedbacks.all()

    result = {
        # Interviewers
        "hr_round_interviewer": None,
        "tech_round_interviewer": None,
        "case_study_round_interviewer": None,
        "final_round_interviewer": None,
        "management_client_round_interviewer": None,

        # ---- Scores ----
        "hr_round_score": None,
        "tech_round_score": None,
        "case_study_round_score": None,
        "final_round_score": None,
        "management_client_round_score": None,

        # ---- Common fields ----
        "qualification": None,
        "last_organization": None,
        "notice_period": None,
        "current_ctc": None,
        "expected_ctc": None,
        "remarks": None,
    }

    for fb in feedbacks:
        # ---- Round-wise mapping ----
        if fb.interview_round == "hr_round":
            result["hr_round_interviewer"] = fb.interviewer_name
            result["hr_round_score"] = fb.get_round_avg()

        elif fb.interview_round == "technical_round":
            result["tech_round_interviewer"] = fb.interviewer_name
            result["tech_round_score"] = fb.get_round_avg()

        elif fb.interview_round == "case_study_round":
            result["case_study_round_interviewer"] = fb.interviewer_name
            result["case_study_round_score"] = fb.get_round_avg()

        elif fb.interview_round == "final_round":
            result["final_round_interviewer"] = fb.interviewer_name
            result["final_round_score"] = fb.get_round_avg()

        elif fb.interview_round == "management_client_round":
            result["management_client_round_interviewer"] = fb.interviewer_name
            result["management_client_round_score"] = fb.get_round_avg()

        # ---- Common fields (first non-null wins) ----
        result["qualification"] = result["qualification"] or fb.qualification
        result["last_organization"] = result["last_organization"] or fb.current_organization
        result["notice_period"] = result["notice_period"] or fb.notice_period
        result["current_ctc"] = result["current_ctc"] or fb.current_ctc
        result["expected_ctc"] = result["expected_ctc"] or fb.expected_ctc
        result["remarks"] = result["remarks"] or fb.comments

    return result

class CandidateInterviewSummaryAPIView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, candidate_id):
        candidate = get_object_or_404(JobApplication, id=candidate_id)
        mrf = candidate.job.mrf
        manager = mrf.requested_by
        feedback_data = aggregate_interview_feedback(candidate)
        hiring_type = "Replacement" if mrf.resigned_crafter_name else "New Position"
        response = {
            "candidate_id": str(candidate.id),
            "candidate_name": candidate.candidate_name,
            "experience": candidate.experience_years,
            "designation": candidate.job.mrf.designation.name,
            "department": candidate.job.mrf.department.name,
            "manager_name": manager.name,
            "manager_email": manager.email,
            "hiring_type": hiring_type,
            "offered_ctc": "",
            "office_location": candidate.job.mrf.location,
            "source": candidate.source,
            "mrf": mrf.mrf_name,
            **feedback_data
        }

        return Response(response, status=status.HTTP_200_OK)

class SalaryAnnexureViewSet(ModelViewSet):
    queryset = SalaryAnnexure.objects.select_related("job_application")
    serializer_class = SalaryAnnexureSerializer

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()

        # Apply privacy filter
        # Admins and HR managers can see ALL records (including private ones)
        if user.role not in ['admin', 'hr_manager']:
            qs = qs.filter(
                Q(job_application__job__is_private=False) |
                Q(job_application__job__is_private=True, job_application__job__posted_by=user) |
                Q(job_application__job__is_private=True, job_application__job__selected_viewers=user) |
                Q(job_application__job__is_private=True, job_application__job__assigned_to_consultancy=user) |
                Q(job_application__job__is_private=True, job_application__job__assigned_to_internal_hr=user) |
                Q(job_application__job__is_private=True, job_application__job__assigned_internal_hrs=user) |
                Q(job_application__job__is_private=True, job_application__job__assigned_consultancies=user)
            )

        candidate_id = self.request.query_params.get("candidate_id")

        if candidate_id:
            qs = qs.filter(job_application_id=candidate_id)

        return qs


    def perform_create(self, serializer):
        req_data = _request_payload(self.request)
        save_as_draft = _is_truthy(req_data.get("save_as_draft")) or str(req_data.get("action") or "").strip().lower() == "draft"
        send_to_candidate = _is_truthy(req_data.get("send_to_candidate")) or str(req_data.get("action") or "").strip().lower() == "send_to_candidate"

        annexure = serializer.save(prepared_by=self.request.user)
        log_salary_annexure_history(
            annexure,
            action="created",
            user=self.request.user
        )

        app = annexure.job_application
        if save_as_draft:
            if app.status not in ("salary_annexure_prep", "salary_annexure_review"):
                automation_engine(app, app.status, "salary_annexure_prep")
            try:
                from .utils.zoho_sign import send_salary_annexure_v2_zoho
                send_salary_annexure_v2_zoho(app, annexure)
            except Exception as exc:
                logger.warning("Could not render draft Salary Annexure PDF in perform_create: %s", exc)
            return

        if send_to_candidate:
            ok, reason, _url, _res = _dispatch_annexure_to_candidate_portal(annexure, acting_user=self.request.user)
            if not ok:
                logger.warning("Could not send annexure to candidate portal in perform_create: %s", reason)
            return

        # Default create-and-send flow
        annexure.status = "sent"
        annexure.rejection_reason = ""
        annexure.updated_at = timezone.now()
        annexure.save(update_fields=["status", "rejection_reason", "updated_at"])

        if app.status == "salary_annexure_review":
            ok, reason = True, None
        else:
            ok, reason = automation_engine(app, app.status, "salary_annexure_review")
        if ok:
            from .utils.zoho_sign import send_salary_annexure_v2_zoho
            send_salary_annexure_v2_zoho(app, annexure)
            log_salary_annexure_history(
                annexure,
                action="sent",
                user=self.request.user
            )
            send_salary_annexure_email(annexure, self.request.user)

            return Response({"message": "Salary annexure sent for approval"})
        else:
            annexure.status = "draft"
            annexure.save(update_fields=["status"])
            logger.warning("Could not move application %s to salary_annexure_review in perform_create: %s", app.id, reason)
            return Response({"error": reason})
    
    def perform_update(self, serializer):
        annexure = serializer.save(updated_at=timezone.now())

        log_salary_annexure_history(
            annexure,
            action="updated",
            user=self.request.user,
            remarks="Annexure updated"
        )

    @action(detail=True, methods=["post"], url_path="send-to-candidate")
    def send_to_candidate(self, request, pk=None):
        """
        POST /api/salary-annexures/{id}/send-to-candidate/
        Option 1 in the new workflow: generates a secure tokenized portal link, stores
        latest Salary Annexure PDF, and emails the candidate to Approve or Reject.
        Allowed until the candidate has joined (even after offer acceptance).
        """
        annexure = self.get_object()
        if _is_candidate_joined(annexure.job_application):
            return Response(
                {"error": "Cannot resend salary annexure after the candidate has joined."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        ok, reason, portal_url, pdf_result = _dispatch_annexure_to_candidate_portal(
            annexure, acting_user=request.user
        )
        if not ok:
            return Response({"error": reason}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                "message": "Salary annexure sent to candidate with secure portal link",
                "annexure_id": str(annexure.id),
                "status": annexure.status,
                "version": (getattr(annexure, "revision_count", 0) or 0) + 1,
                "portal_url": portal_url,
                "token": annexure.candidate_portal_token,
                "result": pdf_result,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        req_data = _request_payload(request) or request.data
        if str(req_data.get("target") or "").strip().lower() == "candidate":
            return self.send_to_candidate(request, pk=pk)

        annexure = self.get_object()

        if annexure.status in ["rejected", "approved", "sent"]:
            return Response(
                {"error": f"Cannot sent annexure in '{annexure.status}' state"},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        previous_status = annexure.status
        annexure.status = "sent"
        annexure.rejection_reason = ""
        annexure.updated_at = timezone.now()
        annexure.save(update_fields=["status", "rejection_reason", "updated_at"])

        app = annexure.job_application
        if app.status == "salary_annexure_review":
            ok, reason = True, None
        else:
            ok, reason = automation_engine(app, app.status, "salary_annexure_review")
        if ok:
            from .utils.zoho_sign import send_salary_annexure_v2_zoho
            send_salary_annexure_v2_zoho(app, annexure)
            log_salary_annexure_history(
                annexure,
                action="sent",
                user=request.user
            )
            send_salary_annexure_email(annexure, self.request.user)

            return Response({"message": "Salary annexure sent for approval"})
        else:
            annexure.status = previous_status
            annexure.save(update_fields=["status"])
            return Response({"error": reason}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        """
        HR review step (does NOT change annexure/application status to approved).

        Flow:
          1. Annexure is created and sent to HR (status stays "sent").
          2. HR calls this endpoint → records reviewed_by, emails candidate a
             portal link to approve/reject. Status remains "sent".
          3. Candidate approves via portal → status becomes "approved".
          4. Offer is NEVER auto-sent here; use Offer Letter V2 / send_offer APIs.
        """
        annexure = self.get_object()
        
        if annexure.status == "draft":
            return Response(
                {"error": "Can't approve annexure. Annexure is not sent for approval."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if annexure.status not in ["sent", "approved"]:
            return Response(
                {"error": f"Cannot process annexure in '{annexure.status}' state"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Already fully approved by candidate — do not auto-send offer
        if annexure.status == "approved":
            return Response(
                {
                    "message": (
                        "Annexure is already approved by the candidate. "
                        "Use Offer Letter V2 APIs to create/send the offer (no auto Zoho send)."
                    ),
                    "annexure_id": str(annexure.id),
                    "status": annexure.status,
                    "next_actions": ["create_offer_letter_v2", "send_offer_v2"],
                },
                status=status.HTTP_200_OK,
            )

        # status == "sent": HR review only — do NOT change status
        annexure.reviewed_by = request.user
        annexure.updated_at = timezone.now()
        annexure.save(update_fields=["reviewed_by", "updated_at"])

        log_salary_annexure_history(
            annexure,
            action="hr_reviewed",
            user=request.user,
            remarks="HR reviewed annexure; candidate approval email will be sent. Status unchanged.",
        )

        try:
            from onboarding.utils.send_annexure import send_preparer_hr_decision_notification
            send_preparer_hr_decision_notification(annexure, "approved", reviewed_by=request.user)
        except Exception as notify_exc:
            logger.warning("Failed to notify preparer of HR approval for annexure %s: %s", annexure.id, notify_exc)

        # Generate/refresh portal token and email candidate (personal email pre-DOJ)
        ok, reason, portal_url, _pdf = _dispatch_annexure_to_candidate_portal(
            annexure, acting_user=request.user
        )
        if not ok:
            return Response(
                {
                    "error": f"HR review saved, but candidate portal email failed: {reason}",
                    "annexure_id": str(annexure.id),
                    "status": annexure.status,
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(
            {
                "message": (
                    "HR review recorded. Annexure status unchanged. "
                ),
                "annexure_id": str(annexure.id),
                "status": annexure.status,
                "portal_url": portal_url,
                "next_actions": ["await_candidate_approval"],
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        reason = request.data.get("reason")
        if not reason:
            return Response(
                {"error": "Rejection reason is required"},
                status=status.HTTP_400_BAD_REQUEST
            )
        annexure = self.get_object()

        if annexure.status == "approved":
            return Response(
                {"error": "Approved annexure cannot be rejected"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # allow revision only after rejection or draft
        if annexure.status == "rejected":
            return Response(
                {"error": f"Annexure is already rejected"},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        if annexure.status == "draft":
            return Response(
                {"error": f"Can't reject annexure.Annexure is not sent for approval."},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        annexure.status = "rejected"
        annexure.reviewed_by = request.user
        annexure.rejection_reason = reason
        annexure.save(update_fields=[
            "status",
            "reviewed_by",
            "rejection_reason",
            "revision_count"
        ])

        app = annexure.job_application
        rejection_reason = reason
        ok, engine_error = automation_engine(app, app.status, "rejected_annexure")
        if ok:
            log_salary_annexure_history(
                annexure,
                action="rejected",
                user=request.user,
                remarks=annexure.rejection_reason
            )
            try:
                from onboarding.utils.send_annexure import send_preparer_hr_decision_notification
                send_preparer_hr_decision_notification(
                    annexure, "rejected", reviewed_by=request.user, reason=rejection_reason
                )
            except Exception as notify_exc:
                logger.warning("Failed to notify preparer of HR rejection for annexure %s: %s", annexure.id, notify_exc)

            return Response({"message": "Salary annexure rejected"})
        else:
            return Response({"error": engine_error})

    @action(detail=True, methods=["post"])
    def revise(self, request, pk=None):
        annexure = self.get_object()
        app = annexure.job_application

        # Lock revision only once candidate has actually joined (or been terminated).
        # Before joining, the entire salary annexure process can be revised and re-run
        # (including after offer_accepted / approved annexure).
        if _is_candidate_joined(app):
            return Response(
                {"error": "Salary annexure cannot be revised after the candidate has joined."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Allow revision from draft, sent, rejected, or approved (pre-joining)
        if annexure.status not in ["rejected", "draft", "sent", "approved"]:
            return Response(
                {"error": f"Cannot revise annexure in '{annexure.status}' state"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Update editable fields (including component breakdown & CTC)
        from .utils.pdf_maker import (
            calculate_salary_annexure_from_ctc,
            reconcile_salary_annexure_instance,
            validate_pf_mode_for_ctc,
        )

        component_fields = [
            "basic_da", "basket_allowances", "hra", "medical_allowance",
            "leave_travel_allowance", "telephone_internet_allowance",
            "books_periodicals", "uniform_allowance", "driver_salary",
            "car_maintenance", "meals_allowance", "special_allowance",
            "children_education_allowance", "conveyance_allowance",
            "employer_pf", "employer_insurance", "employer_variable_component",
            "employer_gratuity", "employer_esic",
            "employee_pf", "employee_pt", "employee_esic",
        ]
        editable_fields = [
            "designation",
            "department",
            "grade",
            "pf_mode",
            "effective_from",
            "gross_monthly",
            "ctc_annual",
            "net_monthly",
            *component_fields,
        ]

        req_data = _request_payload(request) or getattr(request, "data", None) or {}
        updated = False
        for field in editable_fields:
            if field in req_data:
                setattr(annexure, field, req_data[field])
                updated = True

        try:
            if _apply_custom_notes_to_annexure(annexure, req_data):
                updated = True
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        offered_ctc = req_data.get("offered_ctc")
        if offered_ctc is not None:
            updated = True

        if not updated:
            return Response(
                {"error": "No valid fields provided for revision"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # If CTC was revised without individual components, recompute the full breakup
        has_component_override = any(f in req_data for f in component_fields)
        target_ctc = offered_ctc if offered_ctc is not None else req_data.get("ctc_annual")
        effective_ctc_for_pf = target_ctc if target_ctc is not None else getattr(annexure, "ctc_annual", None)
        try:
            validate_pf_mode_for_ctc(effective_ctc_for_pf, pf_mode=getattr(annexure, "pf_mode", None))
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        bonus_rate_arg = req_data.get("bonus_rate")
        custom_bonus_rate_arg = req_data.get("custom_bonus_rate")
        bonus_rate_percent_arg = req_data.get("bonus_rate_percent")
        has_bonus_override = any(
            v is not None and str(v).strip() != ""
            for v in (bonus_rate_arg, custom_bonus_rate_arg, bonus_rate_percent_arg)
        )
        if (target_ctc is not None or has_bonus_override) and not has_component_override:
            try:
                calc = calculate_salary_annexure_from_ctc(
                    effective_ctc_for_pf,
                    grade=getattr(annexure, "grade", None) or "auto",
                    designation=getattr(annexure, "designation", None),
                    department=getattr(annexure, "department", None),
                    pf_mode=getattr(annexure, "pf_mode", None),
                    bonus_rate=bonus_rate_arg,
                    custom_bonus_rate=custom_bonus_rate_arg,
                    bonus_rate_percent=bonus_rate_percent_arg,
                )
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            for k, v in calc.items():
                if k != "ctc_monthly" and hasattr(annexure, k):
                    setattr(annexure, k, v)
        else:
            reconcile_salary_annexure_instance(annexure, save=False)

        # Reset review metadata for new version (including re-opening approved annexures pre-joining)
        annexure.status = "draft"
        annexure.rejection_reason = None
        annexure.reviewed_by = None
        annexure.candidate_responded_at = None
        annexure.revision_count += 1
        annexure.prepared_by = request.user
        
        components_data = req_data.get("components")

        if components_data is not None:
            annexure.components.all().delete()  # simple & safe

            for comp in components_data:
                comp.pop("id", None)
                SalaryComponent.objects.create(
                    annexure=annexure,
                    **comp
                )

        annexure.save()

        # Log the revision
        log_salary_annexure_history(
            annexure,
            action="revised",
            user=request.user,
            remarks=annexure.notes or f"Annexure v{annexure.revision_count + 1} revised and recalculated"
        )

        # Keep new version as Draft if explicitly requested
        save_as_draft = _is_truthy(req_data.get("save_as_draft")) or str(req_data.get("action") or "").strip().lower() == "draft"
        send_to_candidate = _is_truthy(req_data.get("send_to_candidate")) or str(req_data.get("action") or "").strip().lower() == "send_to_candidate"
        app = annexure.job_application
        if save_as_draft:
            automation_engine(app, app.status, "salary_annexure_prep")
            return Response(
                {
                    "message": f"Salary annexure v{annexure.revision_count + 1} saved as draft",
                    "annexure_id": str(annexure.id),
                    "revision_count": annexure.revision_count,
                    "version": annexure.revision_count + 1,
                    "status": annexure.status,
                },
                status=status.HTTP_200_OK,
            )

        if send_to_candidate:
            ok, reason, portal_url, pdf_result = _dispatch_annexure_to_candidate_portal(
                annexure, acting_user=request.user
            )
            if ok:
                return Response(
                    {
                        "message": f"Salary annexure v{annexure.revision_count + 1} saved and resent to candidate portal",
                        "annexure_id": str(annexure.id),
                        "revision_count": annexure.revision_count,
                        "version": annexure.revision_count + 1,
                        "status": annexure.status,
                        "portal_url": portal_url,
                        "result": pdf_result,
                    },
                    status=status.HTTP_200_OK,
                )
            return Response({"error": reason}, status=status.HTTP_400_BAD_REQUEST)

        # Standard move back to salary_annexure_prep then review & resend
        ok, reason = automation_engine(app, app.status, "salary_annexure_prep")
        if ok:
            ok, reason = automation_engine(app, app.status, "salary_annexure_review")

        # --- Resend the updated annexure (recall any previous Zoho version first) ---
        # from .utils.zoho_sign import recall_zoho_annexure, send_salary_annexure_v2_zoho
        # # Recall previous version if it exists (to avoid duplicate documents in Zoho)
        # try:
        #     recall_zoho_annexure(annexure)
        # except Exception:
        #     pass  # best effort

        annexure.status = "sent"
        annexure.rejection_reason = ""
        annexure.updated_at = timezone.now()
        annexure.save(update_fields=["status", "rejection_reason", "updated_at"])

        if ok:
            # send_salary_annexure_v2_zoho(app, annexure)
            log_salary_annexure_history(
                annexure,
                action="sent",
                user=request.user,
                remarks="Resent after revision"
            )
            send_salary_annexure_email(annexure, request.user)

            return Response(
                {
                    "message": "Salary annexure revised, recalculated, and resent successfully",
                    "revision_count": annexure.revision_count,
                    "version": annexure.revision_count + 1,
                    "status": annexure.status,
                },
                status=status.HTTP_200_OK
            )
        else:
            return Response({"error": reason}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=["get"], url_path="default-notes")
    def default_notes(self, request):
        """
        GET /api/salary-annexures/default-notes/
        Returns the default numbered Notes and FBP Notes templates for Salary Annexure
        and Offer Letter Annexure C so the UI can pre-fill & customize them.
        """
        from .utils.pdf_maker import get_default_annexure_notes

        return Response(get_default_annexure_notes(), status=status.HTTP_200_OK)

    @action(detail=True, methods=["get", "patch", "post"], url_path="notes")
    def customize_notes(self, request, pk=None):
        """
        GET / PATCH / POST /api/salary-annexures/{id}/notes/
        Inspect or customize main Annexure Notes, FBP Notes, and extra remarks (`notes`).
        """
        from .utils.pdf_maker import get_default_annexure_notes, resolve_annexure_notes

        annexure = self.get_object()
        if request.method == "GET":
            return Response(
                {
                    "annexure_id": str(annexure.id),
                    "status": annexure.status,
                    "notes": annexure.notes or "",
                    "custom_annexure_notes": annexure.custom_annexure_notes,
                    "effective_notes": {
                        "salary_annexure": resolve_annexure_notes(annexure, variant="salary_annexure"),
                        "offer": resolve_annexure_notes(annexure, variant="offer"),
                    },
                    "defaults": get_default_annexure_notes(),
                },
                status=status.HTTP_200_OK,
            )

        payload = _request_payload(request) or request.data
        try:
            changed = _apply_custom_notes_to_annexure(annexure, payload)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if not changed:
            return Response(
                {"error": "Provide notes, custom_annexure_notes, main_notes, fbp_notes, or reset=true."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        annexure.updated_at = timezone.now()
        annexure.save(update_fields=["notes", "custom_annexure_notes", "updated_at"])

        log_salary_annexure_history(
            annexure,
            action="updated",
            user=request.user,
            remarks="Annexure notes customized",
        )

        # Keep stored Salary Annexure PDF synced when already generated/sent/approved
        if annexure.status in ("sent", "approved"):
            try:
                from .utils.zoho_sign import send_salary_annexure_v2_zoho
                send_salary_annexure_v2_zoho(annexure.job_application, annexure)
            except Exception as exc:
                logger.warning("Could not refresh Salary Annexure PDF after note customization: %s", exc)

        serializer = self.get_serializer(annexure)
        return Response(serializer.data, status=status.HTTP_200_OK)

class SalaryAnnexureHistoryViewSet(ReadOnlyModelViewSet):
    serializer_class = SalaryAnnexureHistorySerializer

    def get_queryset(self):
        """
        Filter by annexure or job application
        """
        user = self.request.user
        qs = SalaryAnnexureHistory.objects.select_related(
            "annexure",
            "performed_by"
        )

        # Apply privacy filter
        # Admins and HR managers can see ALL records (including private ones)
        if user.role not in ['admin', 'hr_manager']:
            qs = qs.filter(
                Q(annexure__job_application__job__is_private=False) |
                Q(annexure__job_application__job__is_private=True, annexure__job_application__job__posted_by=user) |
                Q(annexure__job_application__job__is_private=True, annexure__job_application__job__selected_viewers=user) |
                Q(annexure__job_application__job__is_private=True, annexure__job_application__job__assigned_to_consultancy=user) |
                Q(annexure__job_application__job__is_private=True, annexure__job_application__job__assigned_to_internal_hr=user) |
                Q(annexure__job_application__job__is_private=True, annexure__job_application__job__assigned_internal_hrs=user) |
                Q(annexure__job_application__job__is_private=True, annexure__job_application__job__assigned_consultancies=user)
            )

        annexure_id = self.request.query_params.get("annexure_id")
        job_application_id = self.request.query_params.get("job_application_id")

        if annexure_id:
            qs = qs.filter(annexure_id=annexure_id)

        if job_application_id:
            qs = qs.filter(
                annexure__job_application_id=job_application_id
            )

        return qs.order_by("created_at")
    
# ======================================================================
# [LEGACY] Manual Upload Workflow for Offer Letter
# ======================================================================
class SendForOfferLetterEmailAPI(APIView):
    """
    [LEGACY] Manual upload workflow for Offer Letter.
    Sends an email asking HR / reviewer to manually upload the offer letter.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        job_application = get_object_or_404(JobApplication, id=id)

        recipient_email = request.data.get("email")
        recipient_phone = request.data.get("phone")
        joining_date = request.data.get("joining_date") or job_application.joining_date
        offer_letter_upload_link = f"{settings.FRONTEND_URL}/review-documents/{id}"

        if not recipient_email:
            return Response(
                {"error": "Email is required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        subject = "Document View Required - Offer Letter Creation"

        message = f"""
Hello,

You have been requested to view the salary annexure for the candidate:
{job_application.candidate_name}

Joining Date: {joining_date.strftime("%d-%m-%Y") if joining_date else ""}

After reviewing, kindly generate and upload the offer letter.

Thank you.
"""
        template = f"""
        <html>
            <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:Arial,Helvetica,sans-serif;">
                <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width:620px;margin:0 auto;background-color:#f4f4f7;">
                    <tr>
                        <td align="center" style="padding:30px 15px;">
                            <table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color:#ffffff;border:1px solid #e0e3e9;border-radius:12px;overflow:hidden;box-shadow:0 4px 12px rgba(0,0,0,0.06);">
                                <tr>
                                    <td align="center" style="padding:40px 30px 25px 30px;background:#ffffff;">
                                        <img src="https://hireprostorage.blob.core.windows.net/media/knowcraft_logo.png" alt="Knowcraft Analytics" style="max-width:280px;height:auto;display:block;margin:0 auto;">
                                    </td>
                                </tr>
                                <tr><td style="padding:0 40px;"><hr style="border:0;border-top:1px solid #f0f2f7;margin:0;"></td></tr>
                                <tr>
                                    <td style="padding:35px 40px 45px 40px;color:#333333;font-size:16px;line-height:1.5;">
                                        <p style="margin:0 0 16px 0;">Dear Team,</p>
                                        <p style="margin:0 0 16px 0;">A request has been raised to review the salary annexure for the following candidate:</p>
                                        
                                        <p style="margin:0 0 8px 0;font-weight:600;">Candidate Name: {job_application.candidate_name}</p>
                                        <p style="margin:0 0 24px 0;font-weight:600;">Proposed Joining Date: {joining_date.strftime("%d-%m-%Y") if joining_date else "TBD"}</p>
                                        
                                        <p style="margin:0 0 24px 0;">Kindly review the salary annexure details in the system. Once reviewed, please generate and upload the formal offer letter at your earliest convenience to proceed with the next steps.</p>
                                        
                                        <p style="margin:25px 0 30px 0;text-align:center;">
                                            <a href="{offer_letter_upload_link}" 
                                            style="background-color:#2563eb;color:#ffffff;padding:14px 32px;text-decoration:none;border-radius:6px;font-weight:600;font-size:16px;display:inline-block;">View Annexure & Generate Offer Letter</a>
                                        </p>
                                        
                                        <p style="margin:0 0 16px 0;">If you require any additional information or clarification, please do not hesitate to reach out.</p>
                                        <br>
                                        <p style="margin:20px 0 6px 0;color:#555555;">Thank you for your prompt attention to this matter.</p>
                                        <p style="margin:0;font-weight:700;color:#1f2937;">Team – HR</p>
                                        <p style="margin:4px 0 0 0;color:#555555;font-weight:700;">Knowcraft Analytics Private Limited.</p>
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                </table>
            </body>
        </html>"""
        from .utils.annexure_attachment import get_annexure_attachment
        annexure_attachment = get_annexure_attachment(job_application.documents)
        
        is_private = job_application.job.is_private

        if not is_private:
            send_email(
                subject=subject,
                text=message,
                to=recipient_email,
                template=template,
                attachments=[annexure_attachment] if annexure_attachment else None,
                event="offer_letter_sent",
                email_type="candidate",
                candidate=job_application
            )
        else:
            print(f"Skipping Offer Letter notification for private job: {job_application.job.id}")

        if recipient_phone and not is_private:
            send_text(to=recipient_phone, text=message, candidate=job_application, event="offer_letter")
            if annexure_attachment:
                send_document(to=recipient_phone, text="Salary Annexure", filename=f"{job_application.candidate_name}_annexure.pdf", file_url=job_application.docs.salary_annexure.url, candidate=job_application, event="salary_annexure")
        automation_engine(job_application,job_application.status,"offer_pending")
        return Response(
            {"message": "Review email sent successfully!"},
            status=status.HTTP_200_OK
        )

from .models import OfferDocument
from .utils.zoho_sign import recall_zoho_offer

class RevertOfferAPIView(APIView):
    """
    Recalls an active offer from Zoho Sign, deletes the OfferDocument,
    clears the offer letter file, and reverts the application status
    to 'offer_pending' so HR can update and resend.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        job_application = get_object_or_404(JobApplication, id=id)

        # 1. Recall any active Zoho Sign offers and clear OfferDocument records
        offers = list(
            OfferDocument.objects.filter(application=job_application).order_by("-created_at")
        )
        for offer in offers:
            if (
                job_application.status in ['offer_pending', 'offer_accepted', 'offer_rejected', 'offer_sent', 'joining_pending']
                and (getattr(offer, "status", "") or "").lower() in ['draft', 'sent', 'viewed', 'signed', 'completed']
            ):
                recall_zoho_offer(offer)
            # 2. Delete OfferDocument so the system knows no offer is active
            offer.delete()

        # 3. Clear the created offer letter file from documents
        if hasattr(job_application, 'documents'):
            docs = job_application.documents
            if docs.created_offer_letter:
                # Optionally delete the physical file
                # docs.created_offer_letter.delete(save=False)
                docs.created_offer_letter = None
                docs.save()

        # 4. Revert status back to offer_pending
        job_application.status = "offer_pending"
        job_application.save(update_fields=["status"])
        
        if hasattr(job_application, 'approval_note'):
            note = job_application.approval_note
            note.status = "offer_pending"
            note.save(update_fields=["status"])

        return Response(
            {"message": "Offer successfully reverted to pending stage."},
            status=status.HTTP_200_OK
        )


# ======================================================================
# [LEGACY] Manual Upload Workflow for Salary Annexure
# ======================================================================
class SendForSalaryAnnexureEmailAPI(APIView):
    """
    [LEGACY] Manual upload workflow for Salary Annexure.
    Sends an email asking HR / reviewer to manually review and upload the salary annexure.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        job_application = get_object_or_404(JobApplication, id=id)

        recipient_email = request.data.get("email")
        recipient_phone = request.data.get("phone")
        offered_ctc = request.data.get("offered_ctc")
        joining_date = request.data.get("joining_date") or job_application.joining_date

        if not recipient_email:
            return Response(
                {"error": "Email is required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        # 🔗 Build review link
        review_link = f"{settings.FRONTEND_URL}/upload-salary-annexure/{id}"

        subject = "Document View Required - Salary Annexure Upload"

        message = f"""
Hello,

You have been requested to view the documents for the candidate:
{job_application.candidate_name}

Please review the documents and upload the Salary Annexure using the link below:
{review_link}

Offered CTC: {offered_ctc}

Joining Date: {joining_date.strftime("%d-%m-%Y") if joining_date else ""}

After reviewing, kindly generate and upload the salary annexure.

Thank you.
"""
        template = f"""
        <html>
            <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:Arial,Helvetica,sans-serif;">
                <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width:620px;margin:0 auto;background-color:#f4f4f7;">
                    <tr>
                        <td align="center" style="padding:30px 15px;">
                            <table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color:#ffffff;border:1px solid #e0e3e9;border-radius:12px;overflow:hidden;box-shadow:0 4px 12px rgba(0,0,0,0.06);">
                                <tr>
                                    <td align="center" style="padding:40px 30px 25px 30px;background:#ffffff;">
                                        <img src="https://hireprostorage.blob.core.windows.net/media/knowcraft_logo.png" alt="Knowcraft Analytics" style="max-width:280px;height:auto;display:block;margin:0 auto;">
                                    </td>
                                </tr>
                                <tr><td style="padding:0 40px;"><hr style="border:0;border-top:1px solid #f0f2f7;margin:0;"></td></tr>
                                <tr>
                                    <td style="padding:35px 40px 45px 40px;color:#333333;font-size:16px;line-height:1.5;">
                                        <p style="margin:0 0 16px 0;">Dear Team,</p>
                                        <p style="margin:0 0 16px 0;">The following candidate has submitted their joining documents for review:</p>
                                        
                                        <p style="margin:0 0 8px 0;font-weight:600;">Candidate Name: {job_application.candidate_name}</p>
                                        <p style="margin:0 0 8px 0;font-weight:600;">Offered CTC: {offered_ctc}</p>
                                        <p style="margin:0 0 24px 0;font-weight:600;">Proposed Joining Date: {joining_date.strftime("%d-%m-%Y") if joining_date else "TBD"}</p>
                                        
                                        <p style="margin:0 0 16px 0;">Please review the uploaded documents thoroughly and upload the finalized Salary Annexure using the link below.</p>
                                        
                                        <p style="margin:25px 0 30px 0;text-align:center;">
                                            <a href="{review_link}" 
                                            style="background-color:#2563eb;color:#ffffff;padding:14px 32px;text-decoration:none;border-radius:6px;font-weight:600;font-size:16px;display:inline-block;">Review Documents & Upload Salary Annexure</a>
                                        </p>
                                        
                                        <p style="margin:0 0 16px 0;">Ensure all details align with the offer terms before proceeding. If any discrepancies or clarifications are needed, please contact the HR team promptly.</p>
                                        <br>
                                        <p style="margin:20px 0 6px 0;color:#555555;">Thank you for your support in streamlining the onboarding process.</p>
                                        <p style="margin:0;font-weight:700;color:#1f2937;">Team – HR</p>
                                        <p style="margin:4px 0 0 0;color:#555555;font-weight:700;">Knowcraft Analytics Private Limited.</p>
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>
                </table>
            </body>
        </html>
        """
        from .utils.resume_attachment import get_resume_attachment
        resume_attachment = get_resume_attachment(job_application)

        is_private = job_application.job.is_private

        if not is_private:
            send_email(
                subject=subject,
                text=message,
                to=recipient_email,
                template=template,
                attachments=[resume_attachment] if resume_attachment else None,
                event="salary_annexure_sent",
                email_type="candidate",
                candidate=job_application
            )
        else:
            print(f"Skipping Salary Annexure Prep notification for private job: {job_application.job.id}")

        if recipient_phone and not is_private:
            send_text(to=recipient_phone, text=message, candidate=job_application, event="salary_annexure_sent")
            send_document(to=recipient_phone, text="Candidate Resume", file_url=job_application.resume.url, filename=f'{job_application.candidate_name}_Resume.pdf', candidate=job_application, event="salary_annexure_sent")
        automation_engine(job_application, job_application.status, "salary_annexure_prep")
        return Response(
            {"message": "Salary Annexure review email sent successfully!"},
            status=status.HTTP_200_OK
        )


# ======================================================================
# [V2 WORKFLOW] Auto-Generation APIs for Annexure and Offer Letter
# Follows Workflow V2.xlsx, ANNEXURE.pdf, and Offer Letter - Archit Jindal.pdf
# ======================================================================

class GenerateSalaryAnnexureV2API(APIView):
    """
    [V2 WORKFLOW] Step 3: Auto-generates Salary Annexure from Zoho Template or PDF Maker.
    Saves document to candidate.documents.salary_annexure and advances workflow.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        job_application = get_object_or_404(JobApplication, id=id)
        if _is_candidate_joined(job_application):
            return Response(
                {"error": "Salary annexure cannot be regenerated after the candidate has joined."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        from .utils.zoho_sign import send_salary_annexure_v2_zoho

        annexure = getattr(job_application, "salary_annexure", None)
        offered_ctc = request.data.get("offered_ctc")
        joining_date = request.data.get("joining_date")
        if joining_date:
            job_application.joining_date = joining_date
            job_application.save(update_fields=["joining_date"])

        from decimal import Decimal
        from .utils.pdf_maker import (
            calculate_salary_annexure_from_ctc,
            get_annexure_calculation_metadata,
            reconcile_salary_annexure_instance,
            validate_pf_mode_for_ctc,
        )

        recalculate = bool(request.data.get("recalculate", False))
        explicit_desig = (request.data.get("designation") or "").strip()
        explicit_dept = (request.data.get("department") or "").strip()
        explicit_grade = request.data.get("grade")
        explicit_pf_mode = request.data.get("pf_mode")
        explicit_bonus_rate = request.data.get("bonus_rate")
        explicit_custom_bonus_rate = request.data.get("custom_bonus_rate")
        explicit_bonus_rate_percent = request.data.get("bonus_rate_percent")
        restarted_from_approved = False
        if offered_ctc and (not annexure or recalculate or annexure.status in ("draft", "rejected", "sent", "approved")):
            try:
                validate_pf_mode_for_ctc(offered_ctc, pf_mode=explicit_pf_mode)
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            try:
                job_desig = (
                    job_application.job.designation.name
                    if getattr(job_application, "job", None) and getattr(job_application.job, "designation", None)
                    else (annexure.designation if annexure else "Associate")
                )
                desig = explicit_desig or job_desig
                dept = explicit_dept
                if not dept:
                    try:
                        dept = job_application.job.department.name or ""
                    except Exception:
                        dept = ""
                if not dept:
                    try:
                        dept = job_application.job.mrf.department.name or ""
                    except Exception:
                        dept = getattr(annexure, "department", "") or ""
                meta = get_annexure_calculation_metadata(
                    offered_ctc,
                    grade=explicit_grade or "auto",
                    designation=desig,
                    department=dept,
                    pf_mode=explicit_pf_mode,
                    bonus_rate=explicit_bonus_rate,
                    custom_bonus_rate=explicit_custom_bonus_rate,
                    bonus_rate_percent=explicit_bonus_rate_percent,
                )
                calc = calculate_salary_annexure_from_ctc(
                    offered_ctc,
                    grade=meta["grade"] if explicit_grade is not None else None,
                    designation=desig if (explicit_desig or request.data.get("designation") is not None) else None,
                    department=dept or None,
                    pf_mode=explicit_pf_mode,
                    bonus_rate=explicit_bonus_rate,
                    custom_bonus_rate=explicit_custom_bonus_rate,
                    bonus_rate_percent=explicit_bonus_rate_percent,
                )
                model_fields = {
                    "designation": desig,
                    "department": dept or None,
                    "grade": meta["grade"],
                    "pf_mode": meta["pf_mode"],
                    "effective_from": job_application.joining_date or timezone.now().date(),
                    "ctc_annual": Decimal(str(calc["ctc_annual"])),
                    "gross_monthly": Decimal(str(calc["gross_monthly"])),
                    "net_monthly": Decimal(str(calc["net_monthly"])),
                    "basic_da": Decimal(str(calc["basic_da"])),
                    "basket_allowances": Decimal(str(calc["basket_allowances"])),
                    "hra": Decimal(str(calc["hra"])),
                    "children_education_allowance": Decimal(str(calc["children_education_allowance"])),
                    "telephone_internet_allowance": Decimal(str(calc["telephone_internet_allowance"])),
                    "leave_travel_allowance": Decimal(str(calc["leave_travel_allowance"])),
                    "meals_allowance": Decimal(str(calc["meals_allowance"])),
                    "conveyance_allowance": Decimal(str(calc["conveyance_allowance"])),
                    "books_periodicals": Decimal(str(calc["books_periodicals"])),
                    "special_allowance": Decimal(str(calc["special_allowance"])),
                    "medical_allowance": Decimal(str(calc["medical_allowance"])),
                    "uniform_allowance": Decimal(str(calc["uniform_allowance"])),
                    "driver_salary": Decimal(str(calc["driver_salary"])),
                    "car_maintenance": Decimal(str(calc["car_maintenance"])),
                    "employer_pf": Decimal(str(calc["employer_pf"])),
                    "employer_esic": Decimal(str(calc["employer_esic"])),
                    "employer_insurance": Decimal(str(calc["employer_insurance"])),
                    "employer_variable_component": Decimal(str(calc["employer_variable_component"])),
                    "employer_gratuity": Decimal(str(calc["employer_gratuity"])),
                    "employer_total": Decimal(str(calc["employer_total"])),
                    "employee_pf": Decimal(str(calc["employee_pf"])),
                    "employee_pt": Decimal(str(calc["employee_pt"])),
                    "employee_esic": Decimal(str(calc["employee_esic"])),
                    "employee_total": Decimal(str(calc["employee_total"])),
                }
                if annexure is None:
                    annexure = SalaryAnnexure.objects.create(
                        job_application=job_application,
                        prepared_by=request.user,
                        **model_fields,
                    )
                else:
                    if annexure.status == "approved":
                        restarted_from_approved = True
                        annexure.revision_count = (annexure.revision_count or 0) + 1
                        annexure.reviewed_by = None
                        annexure.candidate_responded_at = None
                        annexure.rejection_reason = None
                        annexure.status = "draft"
                    for k, v in model_fields.items():
                        setattr(annexure, k, v)
                    annexure.prepared_by = request.user
                    annexure.updated_at = timezone.now()
                    annexure.save()
                    if restarted_from_approved:
                        log_salary_annexure_history(
                            annexure,
                            action="revised",
                            user=request.user,
                            remarks="Restarted salary annexure process before joining",
                        )
            except Exception as e:
                logger.warning("Could not auto-create/recalculate SalaryAnnexure: %s", e)
        elif annexure is not None:
            reconcile_salary_annexure_instance(annexure, save=True)

        if annexure is not None:
            try:
                if _apply_custom_notes_to_annexure(annexure, request.data):
                    annexure.updated_at = timezone.now()
                    annexure.save(update_fields=["notes", "custom_annexure_notes", "updated_at"])
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if not annexure:
            return Response(
                {"error": "Salary Annexure details not found for candidate. Please save salary details or provide offered_ctc."},
                status=status.HTTP_400_BAD_REQUEST
            )

        action_val = str(request.data.get("action") or "").strip().lower()
        save_as_draft = _is_truthy(request.data.get("save_as_draft")) or action_val == "draft"
        send_to_candidate = _is_truthy(request.data.get("send_to_candidate")) or action_val == "send_to_candidate"

        if save_as_draft:
            result = send_salary_annexure_v2_zoho(job_application, annexure)
            annexure.status = "draft"
            annexure.updated_at = timezone.now()
            annexure.save(update_fields=["status", "updated_at"])
            ok, reason = automation_engine(job_application, job_application.status, "salary_annexure_prep")
            log_salary_annexure_history(
                annexure,
                action="created",
                user=request.user,
                remarks="Saved as draft",
            )
            return Response(
                {
                    "message": "Salary annexure saved as draft",
                    "annexure_id": str(annexure.id),
                    "status": annexure.status,
                    "grade": getattr(annexure, "grade", None),
                    "department": getattr(annexure, "department", None),
                    "transition_ok": ok,
                    "transition_reason": reason if not ok else None,
                    "result": result,
                },
                status=status.HTTP_200_OK,
            )

        if send_to_candidate:
            ok, reason, portal_url, result = _dispatch_annexure_to_candidate_portal(
                annexure, acting_user=request.user
            )
            if not ok:
                return Response({"error": reason}, status=status.HTTP_400_BAD_REQUEST)
            return Response(
                {
                    "message": "Salary annexure sent to candidate portal successfully",
                    "annexure_id": str(annexure.id),
                    "status": annexure.status,
                    "portal_url": portal_url,
                    "token": annexure.candidate_portal_token,
                    "transition_ok": True,
                    "result": result,
                },
                status=status.HTTP_200_OK,
            )

        result = send_salary_annexure_v2_zoho(job_application, annexure)
        annexure.status = "sent"
        annexure.rejection_reason = ""
        annexure.updated_at = timezone.now()
        annexure.save(update_fields=["status", "rejection_reason", "updated_at"])

        if job_application.status == "salary_annexure_review":
            ok, reason = True, None
        else:
            ok, reason = automation_engine(job_application, job_application.status, "salary_annexure_review")
        if ok:
            log_salary_annexure_history(
                annexure,
                action="sent",
                user=request.user,
            )
            send_salary_annexure_email(annexure, request.user)

        return Response(
            {
                "message": "Salary annexure auto-generated and sent for approval via V2 workflow",
                "annexure_id": str(annexure.id),
                "transition_ok": ok,
                "transition_reason": reason if not ok else None,
                "result": result,
            },
            status=status.HTTP_200_OK
        )


class GenerateOfferLetterV2API(APIView):
    """
    [V2 WORKFLOW] Step 4: Auto-generates Offer Letter from Zoho Template or PDF Maker.
    Supports Option 2 (Direct Create Offer Letter), draft saving, and sending saved OfferDocument versions.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        job_application = get_object_or_404(JobApplication, id=id)
        joining_date = request.data.get("joining_date") or job_application.joining_date
        branch_address = request.data.get("branch_address") or request.data.get("office_location")
        extra_data = _extract_annexure_notes_extra_data(request.data)

        try:
            incoming_offer_fields = _extract_offer_fields_payload(request.data)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        save_as_draft = _is_truthy(request.data.get("save_as_draft")) or str(request.data.get("action") or "").strip().lower() == "draft"
        if save_as_draft:
            offer_doc = _save_new_offer_version(
                job_application,
                incoming_fields=incoming_offer_fields,
                user=request.user,
                notes=request.data.get("notes"),
                action="created",
            )
            if job_application.status not in ("offer_pending", "offer_sent"):
                automation_engine(job_application, job_application.status, "offer_pending")
            return Response(
                {
                    "message": f"Offer letter v{offer_doc.version} saved as draft",
                    "offer_document": OfferDocumentSerializer(offer_doc, context={"request": request}).data,
                },
                status=status.HTTP_201_CREATED,
            )

        from .utils.zoho_sign import send_offer_letter_v2_zoho

        merged_extra = {**extra_data, **incoming_offer_fields}
        send_kwargs = {
            "reconfirmed_joining_date": joining_date,
            "branch_address": branch_address,
        }
        if merged_extra:
            send_kwargs["extra_data"] = merged_extra
        offer_doc_id = request.data.get("offer_document_id")
        if offer_doc_id:
            offer_doc = get_object_or_404(OfferDocument, id=offer_doc_id, application=job_application)
            send_kwargs["offer_doc"] = offer_doc

        result = send_offer_letter_v2_zoho(job_application, **send_kwargs)
        return Response(
            {
                "message": "Offer letter auto-generated and dispatched successfully via V2 workflow",
                "result": result
            },
            status=status.HTTP_200_OK
        )


class PreviewSalaryAnnexureV2PDFAPI(APIView):
    """
    [V2 WORKFLOW] Inline preview/download of the auto-generated Salary Annexure PDF (ANNEXURE.pdf layout).
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, id):
        from django.http import HttpResponse
        from .utils.pdf_maker import generate_salary_annexure_pdf
        job_application = get_object_or_404(JobApplication, id=id)
        annexure = getattr(job_application, "salary_annexure", None)
        if not annexure:
            return Response({"error": "No salary annexure details found for candidate"}, status=status.HTTP_404_NOT_FOUND)
        extra_data = _extract_annexure_notes_extra_data(request.query_params)
        if extra_data:
            filename, pdf_bytes, mime = generate_salary_annexure_pdf(annexure, extra_data=extra_data)
        else:
            filename, pdf_bytes, mime = generate_salary_annexure_pdf(annexure)
        response = HttpResponse(pdf_bytes, content_type=mime)
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response


class PreviewOfferLetterV2PDFAPI(APIView):
    """
    [V2] **Always** returns a personalized PDF using the new Final Offer Letter
    templates (@Final Offer Letter_US Accounts.docx / @Final Offer Letter_General.docx).

    - US Taxation / Accounts team → 6-month probation
    - All other departments → 3-month probation
    - Salutation Mr./Ms. derived from candidate gender (or neutral fallback)
    - Branch / office address resolved via `resolve_branch_location()`
    - Full branded letterhead, Annexure A/B/C tables matching Final Offer Letter_*.docx
    - Guarantees PDF output (application/pdf) so the frontend viewer never
      shows the old "We can't open this file" error.

    The legacy DOCX path has been completely removed from preview.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, id):
        from django.http import HttpResponse
        from .utils.pdf_maker import generate_offer_letter_pdf
        job_application = get_object_or_404(JobApplication, id=id)
        annexure = getattr(job_application, "salary_annexure", None)

        branch_address = request.query_params.get("branch_address")
        reconfirmed_joining_date = request.query_params.get("joining_date")
        extra_data = _extract_annexure_notes_extra_data(request.query_params)

        latest_offer_fields = {}
        try:
            offer_id = request.query_params.get("offer_id")
            if hasattr(job_application, "_meta"):
                qs = OfferDocument.objects.filter(application=job_application)
                target_offer = qs.filter(id=offer_id).first() if offer_id else qs.filter(is_latest=True).order_by("-version", "-created_at").first()
                if target_offer and isinstance(getattr(target_offer, "offer_fields", None), dict):
                    latest_offer_fields = dict(target_offer.offer_fields)
        except Exception:
            latest_offer_fields = {}

        merged_extra = {**latest_offer_fields, **extra_data}
        # Explicitly call the V2 PDF generator (never falls back to old DOCX)
        # Force PDF output to prevent "We can't open this file" errors in frontend viewers
        gen_kwargs = {
            "reconfirmed_joining_date": reconfirmed_joining_date,
            "branch_address": branch_address,
        }
        if merged_extra:
            gen_kwargs["extra_data"] = merged_extra
        filename, content, mime = generate_offer_letter_pdf(
            job_application,
            annexure,
            **gen_kwargs,
        )

        # Guarantee PDF content type and .pdf extension (critical for browser viewers)
        if not filename.lower().endswith('.pdf'):
            filename = filename.rsplit('.', 1)[0] + '.pdf'
        if mime != 'application/pdf':
            mime = 'application/pdf'

        response = HttpResponse(content, content_type=mime)
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response


def _handle_send_statutory_esign_request(job_application, payload):
    """Shared validation & direct Zoho Sign statutory dispatch for onboarding views."""
    from .utils.zoho_sign import (
        STATUTORY_DIRECT_DOC_TYPES,
        ZohoSignDispatchError,
        send_statutory_documents_to_zoho,
    )

    doc_types = payload.get("doc_types")
    if doc_types is not None:
        if not isinstance(doc_types, (list, tuple)):
            return Response(
                {"error": "doc_types must be a list of document codes."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        invalid = [
            str(dt) for dt in doc_types
            if str(dt).strip().upper() not in STATUTORY_DIRECT_DOC_TYPES
        ]
        if invalid:
            return Response(
                {"error": f"Unsupported statutory doc_types: {', '.join(invalid)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

    try:
        results = send_statutory_documents_to_zoho(
            candidate=job_application,
            doc_types=doc_types,
            include_bond=payload.get("include_bond"),
            is_quicksend=bool(payload.get("is_quicksend", True)),
            zoho_only=bool(payload.get("zoho_only", False)),
            role_overrides=payload.get("role_overrides"),
            branch_address=payload.get("branch_address"),
            extra_data=payload.get("extra_data") or None,
            reconfirmed_joining_date=payload.get("joining_date"),
            force_resend=bool(payload.get("force_resend", False)),
            force_regenerate=bool(payload.get("force_regenerate", False)),
        )
    except ZohoSignDispatchError as exc:
        return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    has_errors = any(r.get("status") == "error" for r in results)
    http_status = status.HTTP_207_MULTI_STATUS if has_errors else status.HTTP_200_OK
    return Response(
        {
            "message": "Statutory e-sign documents processed successfully via direct Zoho workflow.",
            "job_application": str(job_application.id),
            "candidate_name": job_application.candidate_name,
            "total": len(results),
            "results": results,
        },
        status=http_status,
    )


class SendStatutoryEsignV2API(APIView):
    """
    [V2 WORKFLOW] Auto-generate Statutory Document PDFs (SA, NDA, BOND, ISMS_1,
    ISMS_2, HANDBOOK) directly from code / Statutory Documents/ and dispatch them
    to Zoho Sign without requiring manual HR PDF uploads.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        job_application = get_object_or_404(JobApplication, id=id)
        return _handle_send_statutory_esign_request(job_application, request.data)


class PreviewStatutoryDocumentV2PDFAPI(APIView):
    """
    [V2 WORKFLOW] Inline preview/download of any auto-generated Statutory Document
    PDF (SA, NDA, BOND, ISMS_1, ISMS_2, HANDBOOK).
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, id, doc_type):
        from django.http import HttpResponse
        from .utils.pdf_maker import generate_statutory_document_pdf
        from .utils.zoho_sign import STATUTORY_DIRECT_DOC_TYPES

        code = (doc_type or "").strip().upper()
        if code not in STATUTORY_DIRECT_DOC_TYPES:
            return Response(
                {"error": f"Unsupported statutory doc_type '{doc_type}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        job_application = get_object_or_404(JobApplication, id=id)
        branch_address = request.query_params.get("branch_address")
        joining_date = request.query_params.get("joining_date")
        use_kyc_ocr = request.query_params.get("use_ocr", "").lower() in ("1", "true", "yes")
        filename, pdf_bytes, mime = generate_statutory_document_pdf(
            job_application,
            doc_type=code,
            reconfirmed_joining_date=joining_date,
            branch_address=branch_address,
            for_esign=True,
            use_kyc_ocr=use_kyc_ocr,
        )
        response = HttpResponse(pdf_bytes, content_type=mime)
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response


# Backwards compatibility aliases
AutoGenerateSalaryAnnexureAPI = GenerateSalaryAnnexureV2API
AutoGenerateOfferLetterAPI = GenerateOfferLetterV2API
PreviewSalaryAnnexurePDFAPI = PreviewSalaryAnnexureV2PDFAPI
PreviewOfferLetterPDFAPI = PreviewOfferLetterV2PDFAPI

from .models import DocuSignOffer
# from .serializers import DocuSignOfferSerializer
# from onboarding.utils.docusign import send_offer_via_docusign
# import hmac
# import hashlib

# class BulkSendOffersAPI(APIView):
#     permission_classes = [permissions.IsAuthenticated]  # Adjust as needed
    
#     def post(self, request):
#         application_ids = request.data.get('application_ids', [])
#         if not application_ids:
#             return Response({"error": "No application IDs provided"}, status=400)
        
#         results = {'success': [], 'failed': []}
#         for app_id in application_ids:
#             try:
#                 application = JobApplication.objects.get(id=app_id)
#                 if application.docusign_offer and application.docusign_offer.status == 'sent':
#                     results['failed'].append({'id': app_id, 'reason': 'Already sent'})
#                     continue
                
#                 # Assume offer exists; generate if not (extend OfferDocument logic if needed)
#                 if not hasattr(application, 'offerdocument') or not application.offerdocument:
#                     # Placeholder: create offer doc if missing
#                     pass  # Implement offer generation
                
#                 ok, result = send_offer_via_docusign(application)
#                 if ok:
#                     results['success'].append({'id': app_id, 'envelope_id': result})
#                     # Trigger automation if needed
#                     automation_engine(application, application.status, 'offer_sent')
#                 else:
#                     results['failed'].append({'id': app_id, 'reason': result})
#             except JobApplication.DoesNotExist:
#                 results['failed'].append({'id': app_id, 'reason': 'Application not found'})
        
#         return Response(results)

# class DocuSignWebhookAPI(APIView):
#     permission_classes = [permissions.AllowAny]  # Webhook no auth, but verify below
    
#     def post(self, request):
#         data = request.data
#         if not isinstance(data, list):
#             return Response(status=400)
        
#         for event in data:
#             envelope_id = event.get('envelopeId')
#             status = event.get('status')
            
#             try:
#                 docusign_offer = DocuSignOffer.objects.get(envelope_id=envelope_id)
#                 old_status = docusign_offer.status
#                 docusign_offer.status = status.lower()
                
#                 if status.lower() == 'completed':
#                     docusign_offer.signed_date = event.get('completedDateTime')
#                     # Get signing URL or details if needed
#                     docusign_offer.signed_url = event.get('signedUrl', '')  # Adjust from event
                
#                 docusign_offer.save()
                
#                 application = docusign_offer.job_application
#                 # Trigger status update based on DocuSign status
#                 if status.lower() == 'completed':
#                     automation_engine(application, application.status, 'offer_signed')
#                 elif status.lower() in ['declined', 'voided']:
#                     automation_engine(application, application.status, 'offer_declined')
                
#                 logger.info(f"Webhook updated {envelope_id}: {old_status} -> {status}")
                
#             except DocuSignOffer.DoesNotExist:
#                 logger.warning(f"Webhook for unknown envelope: {envelope_id}")
        
#         return Response({"status": "received"}, status=200)


from .utils.docusign import DocuSignService
from django.http import JsonResponse
def send_offer_letter_view(request, application_id):
    try:
        application = JobApplication.objects.get(id=application_id)
        if application.job.is_private:
            return JsonResponse({"error": "Cannot send DocuSign offer for private job. Communication is suppressed."}, status=400)


        if not application.candidate_email:
            return JsonResponse({"error": "Candidate email missing"}, status=400)

        service = DocuSignService()
        envelope_id = service.send_offer(application)

        # Create or update DocuSignOffer
        offer, created = DocuSignOffer.objects.update_or_create(
            job_application=application,
            defaults={
                "envelope_id": envelope_id,
                "status": "sent",
                "signer_email": application.candidate_email,
            }
        )

        # Update main status
        application.status = "offer_sent"
        application.save()

        return JsonResponse({
            "message": "Offer sent successfully",
            "envelope_id": envelope_id,
            "created": created
        })

    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)

def bulk_send_offers(request):
    applications = JobApplication.objects.filter(
        status="approved",
        candidate_email__isnull=False,
        job__is_private=False
    )

    service = DocuSignService()
    success_count = 0

    for app in applications:
        try:
            envelope_id = service.send_offer(app)

            DocuSignOffer.objects.update_or_create(
                job_application=app,
                defaults={
                    "envelope_id": envelope_id,
                    "status": "sent",
                    "signer_email": app.candidate_email,
                }
            )

            app.status = "offer_sent"
            app.save()

            success_count += 1

        except Exception as e:
            print(f"Error sending to {app.id}: {str(e)}")

    return JsonResponse({
        "message": "Bulk offers sent",
        "count": success_count
    })

import json
from django.views.decorators.csrf import csrf_exempt
from django.http import HttpResponse
import xmltodict

@csrf_exempt
def docusign_webhook(request):
    try:
        print("🔥 WEBHOOK HIT")

        content_type = request.content_type  # Fixed typo: content_ytpe -> content_type
        print("Content-Type:", content_type)

        # 🧠 Handle JSON
        if "application/json" in content_type:
            data = json.loads(request.body)

        # 🧠 Handle XML (DocuSign default)
        else:
            data = xmltodict.parse(request.body)

            # Extract actual data
            data = data.get("DocuSignEnvelopeInformation", {})
        
        print("Parsed Data:", data)

        envelope_id = data.get("envelopeId")
        status = data.get("status")

        print(f"Envelope: {envelope_id}, Status: {status}")

        offer = DocuSignOffer.objects.filter(envelope_id=envelope_id).first()

        if not offer:
            print("Offer not found")
            return HttpResponse(status=200)

        # ✅ Status mapping
        if status == "completed":
            offer.status = "signed"
            offer.signed_date = timezone.now()
            offer.job_application.offer_accepted_date = offer.signed_date.date()
            offer.job_application.save()
            automation_engine(offer.job_application, offer.job_application.status, "offer_accepted")

        elif status == "declined":
            offer.status = "declined"
            automation_engine(offer.job_application, offer.job_application.status, "offer_rejected")

        elif status == "voided":
            offer.status = "voided"

        offer.save()

        return HttpResponse(status=200)

    except Exception as e:
        print("❌ Webhook Error:", str(e))
        return HttpResponse(status=400)

import zipfile
import io
import os
import requests
from django.http import StreamingHttpResponse,Http404
# from azure.storage.blob import BlobServiceClient

class DownloadJobApplicationDocumentsView(APIView):
    permission_classes = [permissions.AllowAny]
    def get(self, request, id):
        try:
            candidate = JobApplication.objects.filter(id=id).first()
            if not candidate:
                raise Http404("No candidate found for the provided ID") 
            
            docs = JobApplicationDocument.objects.filter(job_application=candidate).first()

            FOLDER_MAPPING = {
                # 1. Education Documents
                "tenth_certificate": "1. Education Documents",
                "twelfth_certificate": "1. Education Documents",
                "graduation_certificate": "1. Education Documents",
                "post_graduation_certificate": "1. Education Documents",
                "additional_certificate_1": "1. Education Documents",
                "additional_certificate_2": "1. Education Documents",
                "additional_certificate_3": "1. Education Documents",

                # 2. Personal Documents
                "pan": "2. Personal Documents",
                "aadhaar": "2. Personal Documents",
                "photograph": "2. Personal Documents",
                "passport": "2. Personal Documents",
                "address_proof": "2. Personal Documents",

                # 3. Last Organization Documents
                "offer_letter_1": "3. Last Organization Documents",
                "offer_letter_2": "3. Last Organization Documents",
                "experience_letter_1": "3. Last Organization Documents",
                "experience_letter_2": "3. Last Organization Documents",
                "salary_slip_1": "3. Last Organization Documents",
                "salary_slip_2": "3. Last Organization Documents",
                "salary_slip_3": "3. Last Organization Documents",
                "bank_statement": "3. Last Organization Documents",
                "relieving_letter": "3. Last Organization Documents",
                "increment_letter": "3. Last Organization Documents",
                "resignation_letter": "3. Last Organization Documents",
                "resignation_acceptance": "3. Last Organization Documents",

                # 5d. Offer Letter
                "salary_annexure": "5. Knowcraft Documents/d. Offer Letter",
                "created_offer_letter": "5. Knowcraft Documents/d. Offer Letter",
            }

            # List of tuples: (download_file, target_folder)
            download_items = []

            if docs:
                for field in docs._meta.get_fields():
                    if isinstance(field, FileField):
                        file_name = field.name
                        if hasattr(docs, file_name):
                            docu = getattr(docs, file_name)
                            if docu:
                                folder = FOLDER_MAPPING.get(file_name, "Other Documents")
                                download_items.append((docu, folder))

            # 4. Resume & Report
            if candidate.resume:
                download_items.append((candidate.resume, "4. Resume and Feedback"))
            if candidate.resume_report:
                download_items.append((candidate.resume_report, "4. Resume and Feedback"))

            # 5. Knowcraft Documents: Esign Tasks
            joining_doc_types = {"FORM_2", "NOMINATION_INS", "FORM_F", "KRA", "FORM_11"}
            sa_isms_doc_types = {"SA", "NDA", "BOND", "IT_ASSET", "UNDERTAKING", "ISMS_1", "ISMS_2", "HANDBOOK"}

            for esign in DocumentEsignTask.objects.filter(job_application=candidate):
                target_file = esign.signed_file or esign.source_file
                if target_file:
                    if esign.doc_type in joining_doc_types:
                        folder = "5. Knowcraft Documents/a. Joining Documents"
                    elif esign.doc_type in sa_isms_doc_types:
                        folder = "5. Knowcraft Documents/b. Service Agreement and ISMS"
                    else:
                        folder = "5. Knowcraft Documents/a. Joining Documents"
                    download_items.append((target_file, folder))

            # 5d. Offer Documents
            for offer_doc in OfferDocument.objects.filter(application=candidate):
                if offer_doc.signed_file:
                    download_items.append((offer_doc.signed_file, "5. Knowcraft Documents/d. Offer Letter"))

            # 5e. Onboarding Call Transcripts
            for call in candidate.onboarding_calls.all():
                if call.transcript_file:
                    download_items.append((call.transcript_file, "5. Knowcraft Documents/e. Welcome Note"))

            from slots.models import InterviewFeedback
            from onboarding.utils.pdf_maker import generate_interview_feedback_pdf, generate_approval_note_pdf

            feedbacks = InterviewFeedback.objects.filter(job_application=candidate).order_by("interview_date")
            approval_notes = ApprovalNote.objects.filter(candidate=candidate).order_by("-created_at")

            if not download_items and not feedbacks.exists() and not approval_notes.exists():
                raise Http404("No documents found for the provided candidate ID")

            in_memory_zip = io.BytesIO()
            with zipfile.ZipFile(in_memory_zip, mode='w') as zipf:
                for download_file, folder in download_items:
                    file_path = download_file.url
                    if file_path:
                        file_path = file_path.split("?")[0]
                    original_filename = os.path.basename(file_path)
                    prefix, extension = os.path.splitext(original_filename)
                    clean_filename = f"{prefix}{extension}".replace('_', ' ').title()
                    arcname = f"{folder}/{candidate.candidate_name}_{clean_filename}"

                    if settings.USE_AZURE_MEDIA and file_path.startswith(('http://', 'https://')):
                        response = requests.get(file_path)
                        if response.status_code == 200:
                            zipf.writestr(arcname, response.content)
                        else:
                            logger.warning(f"Failed to download for zip: {file_path}")
                    else:
                        try:
                            # Try direct local filesystem read
                            local_path = download_file.path if hasattr(download_file, 'path') else file_path
                            zipf.write(local_path, arcname=arcname)
                        except Exception:
                            # Fallback if path doesn't exist locally
                            try:
                                zipf.writestr(arcname, download_file.read())
                            except Exception as read_err:
                                logger.warning(f"Failed to read file for zip: {read_err}")

                # 4. Interview Feedbacks — one branded PDF per round
                for fb in feedbacks:
                    try:
                        fb_filename, fb_pdf_bytes, _ = generate_interview_feedback_pdf(fb)
                        zipf.writestr(f"4. Resume and Feedback/{fb_filename}", fb_pdf_bytes)
                    except Exception as e:
                        logger.warning(f"Could not generate interview feedback PDF for feedback {fb.id}: {e}")

                # 4. Approval Notes — one branded PDF per note
                for note in approval_notes:
                    try:
                        an_filename, an_pdf_bytes, _ = generate_approval_note_pdf(note)
                        zipf.writestr(f"4. Resume and Feedback/{an_filename}", an_pdf_bytes)
                    except Exception as e:
                        logger.warning(f"Could not generate approval note PDF for note {note.id}: {e}")

            in_memory_zip.seek(0)
            response = StreamingHttpResponse(in_memory_zip, content_type='application/zip')
            response['Content-Disposition'] = f'attachment; filename="{candidate.candidate_name} Documents.zip"'
            return response

        except JobApplicationDocument.DoesNotExist:
            raise Http404("One or more documents do not exist")
        except Exception as e:
            return HttpResponse(f'Error creating zip file: {str(e)}', status=404)


class DownloadAllDocumentsAPIView(APIView):
    """
    Separate API to download all documents for a candidate as a zip archive,
    structured into the exact 5 folders and subfolders from the All Documents API:
    1. Education Documents
    2. Personal Documents
    3. Last Organization Documents
    4. Resume and Feedback
    5. Knowcraft Documents:
       a. Joining Documents
       b. Service Agreement and ISMS
       c. BGV
       d. Offer Letter
       e. Welcome Note
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, id):
        try:
            candidate = JobApplication.objects.filter(id=id).first()
            if not candidate:
                raise Http404("No candidate found for the provided ID")

            FOLDER_MAPPING = {
                # 1. Education Documents
                "tenth_certificate": ("1. Education Documents", "10th Marksheet Certificate"),
                "twelfth_certificate": ("1. Education Documents", "12th Marksheet Certificate"),
                "graduation_certificate": ("1. Education Documents", "Graduation Certificate"),
                "post_graduation_certificate": ("1. Education Documents", "Post Graduation Certificate"),
                "additional_certificate_1": ("1. Education Documents", "Professional Certification 1"),
                "additional_certificate_2": ("1. Education Documents", "Professional Certification 2"),
                "additional_certificate_3": ("1. Education Documents", "Professional Certification 3"),

                # 2. Personal Documents
                "pan": ("2. Personal Documents", "PAN Card"),
                "aadhaar": ("2. Personal Documents", "Aadhaar Card"),
                "photograph": ("2. Personal Documents", "Passport Photograph"),
                "passport": ("2. Personal Documents", "Passport"),
                "address_proof": ("2. Personal Documents", "Address Proof"),

                # 3. Last Organization Documents
                "offer_letter_1": ("3. Last Organization Documents", "Offer Letter 1"),
                "offer_letter_2": ("3. Last Organization Documents", "Offer Letter 2"),
                "experience_letter_1": ("3. Last Organization Documents", "Experience Letter 1"),
                "experience_letter_2": ("3. Last Organization Documents", "Experience Letter 2"),
                "salary_slip_1": ("3. Last Organization Documents", "Salary Slip 1"),
                "salary_slip_2": ("3. Last Organization Documents", "Salary Slip 2"),
                "salary_slip_3": ("3. Last Organization Documents", "Salary Slip 3"),
                "bank_statement": ("3. Last Organization Documents", "Bank Statement"),
                "relieving_letter": ("3. Last Organization Documents", "Relieving Letter"),
                "increment_letter": ("3. Last Organization Documents", "Increment Appraisal Letter"),
                "resignation_letter": ("3. Last Organization Documents", "Resignation Letter"),
                "resignation_acceptance": ("3. Last Organization Documents", "Resignation Acceptance"),

                # 5d. Offer Letter
                "salary_annexure": ("5. Knowcraft Documents/d. Offer Letter", "Salary Annexure"),
                "created_offer_letter": ("5. Knowcraft Documents/d. Offer Letter", "Offer Letter"),
            }

            zip_entries = []

            def _fetch_file_content(file_obj):
                if not file_obj:
                    return None
                file_url = getattr(file_obj, "url", None)
                if settings.USE_AZURE_MEDIA and file_url and file_url.startswith(("http://", "https://")):
                    clean_url = file_url.split("?")[0]
                    try:
                        res = requests.get(clean_url, timeout=30)
                        if res.status_code == 200:
                            return res.content
                    except Exception as e:
                        logger.warning(f"Error downloading file from URL {clean_url}: {e}")
                try:
                    if hasattr(file_obj, "read"):
                        file_obj.seek(0)
                        return file_obj.read()
                    elif hasattr(file_obj, "path") and os.path.exists(file_obj.path):
                        with open(file_obj.path, "rb") as f:
                            return f.read()
                except Exception as e:
                    logger.warning(f"Error reading file {file_obj}: {e}")
                return None

            # ── 1, 2, 3: JobApplicationDocument ──
            docs = JobApplicationDocument.objects.filter(job_application=candidate).first()
            if docs:
                for field in docs._meta.get_fields():
                    if isinstance(field, FileField):
                        file_name = field.name
                        if hasattr(docs, file_name):
                            file_val = getattr(docs, file_name)
                            if file_val:
                                content = _fetch_file_content(file_val)
                                if content:
                                    folder, friendly_name = FOLDER_MAPPING.get(file_name, ("Other Documents", file_name.replace("_", " ").title()))
                                    orig_name = os.path.basename(file_val.name)
                                    ext = os.path.splitext(orig_name)[1] or ".pdf"
                                    arcname = f"{folder}/{candidate.candidate_name}_{friendly_name}{ext}"
                                    zip_entries.append((arcname, content))

            # ── 4: Resume and Feedback ──
            if candidate.resume:
                res_content = _fetch_file_content(candidate.resume)
                if res_content:
                    ext = os.path.splitext(os.path.basename(candidate.resume.name))[1] or ".pdf"
                    zip_entries.append((f"4. Resume and Feedback/{candidate.candidate_name}_Resume{ext}", res_content))

            if candidate.resume_report:
                rep_content = _fetch_file_content(candidate.resume_report)
                if rep_content:
                    ext = os.path.splitext(os.path.basename(candidate.resume_report.name))[1] or ".pdf"
                    zip_entries.append((f"4. Resume and Feedback/{candidate.candidate_name}_Resume_Report{ext}", rep_content))

            # Interview Feedbacks — one branded PDF per round
            from slots.models import InterviewFeedback
            from onboarding.utils.pdf_maker import generate_interview_feedback_pdf, generate_approval_note_pdf
            feedbacks = InterviewFeedback.objects.filter(job_application=candidate).order_by("interview_date")
            for fb in feedbacks:
                try:
                    fb_filename, fb_pdf_bytes, _ = generate_interview_feedback_pdf(fb)
                    zip_entries.append((f"4. Resume and Feedback/{fb_filename}", fb_pdf_bytes))
                except Exception as e:
                    logger.warning(f"Could not generate interview feedback PDF for feedback {fb.id}: {e}")

            # Approval Notes — one branded PDF per note
            approval_notes = ApprovalNote.objects.filter(candidate=candidate).order_by("-created_at")
            for note in approval_notes:
                try:
                    an_filename, an_pdf_bytes, _ = generate_approval_note_pdf(note)
                    zip_entries.append((f"4. Resume and Feedback/{an_filename}", an_pdf_bytes))
                except Exception as e:
                    logger.warning(f"Could not generate approval note PDF for note {note.id}: {e}")

            # ── 5: Knowcraft Documents ──
            joining_doc_types = {"FORM_2", "NOMINATION_INS", "FORM_F", "KRA", "FORM_11"}
            sa_isms_doc_types = {"SA", "NDA", "BOND", "IT_ASSET", "UNDERTAKING", "ISMS_1", "ISMS_2", "HANDBOOK"}

            for esign in DocumentEsignTask.objects.filter(job_application=candidate):
                target_file = esign.signed_file or esign.source_file
                if target_file:
                    c = _fetch_file_content(target_file)
                    if c:
                        ext = os.path.splitext(os.path.basename(target_file.name))[1] or ".pdf"
                        doc_label = esign.get_doc_type_display().replace("/", "-")
                        if esign.doc_type in joining_doc_types:
                            folder = "5. Knowcraft Documents/a. Joining Documents"
                        elif esign.doc_type in sa_isms_doc_types:
                            folder = "5. Knowcraft Documents/b. Service Agreement and ISMS"
                        else:
                            folder = "5. Knowcraft Documents/a. Joining Documents"
                        zip_entries.append((f"{folder}/{candidate.candidate_name}_{doc_label}{ext}", c))

            # Onboarding Form Attachments
            onboarding_form = getattr(candidate, "onboarding_form", None)
            if onboarding_form:
                for att in onboarding_form.attachments.all():
                    c = _fetch_file_content(att.file)
                    if c:
                        orig_name = att.name or os.path.basename(att.file.name)
                        zip_entries.append((f"5. Knowcraft Documents/a. Joining Documents/{candidate.candidate_name}_{orig_name}", c))

            # 5c. BGV
            bgv_record = CandidateBGV.objects.filter(candidate=candidate).first()
            if bgv_record and bgv_record.report_url:
                bgv_text = f"Candidate: {candidate.candidate_name}\nBGV Status: {bgv_record.status}\nReport URL: {bgv_record.report_url}\n"
                zip_entries.append(("5. Knowcraft Documents/c. BGV/BGV_Report_Details.txt", bgv_text.encode("utf-8")))

            # 5d. Offer Documents
            for offer_doc in OfferDocument.objects.filter(application=candidate):
                if offer_doc.signed_file:
                    c = _fetch_file_content(offer_doc.signed_file)
                    if c:
                        ext = os.path.splitext(os.path.basename(offer_doc.signed_file.name))[1] or ".pdf"
                        zip_entries.append((f"5. Knowcraft Documents/d. Offer Letter/{candidate.candidate_name}_Signed_Offer{ext}", c))

            # 5e. Welcome Note & Call transcripts
            welcome_logs = EmailLog.objects.filter(candidate=candidate).filter(
                Q(event__icontains="welcome") | Q(subject__icontains="welcome")
            ).order_by("-sent_at")
            if welcome_logs.exists():
                w_log = welcome_logs.first()
                body = w_log.body_html or w_log.body_text or "Welcome to Knowcraft Analytics!"
                ext = ".html" if w_log.body_html else ".txt"
                zip_entries.append((f"5. Knowcraft Documents/e. Welcome Note/Welcome_Note{ext}", body.encode("utf-8")))

            for call in candidate.onboarding_calls.all():
                if call.transcript_file:
                    c = _fetch_file_content(call.transcript_file)
                    if c:
                        ext = os.path.splitext(os.path.basename(call.transcript_file.name))[1] or ".txt"
                        zip_entries.append((f"5. Knowcraft Documents/e. Welcome Note/{candidate.candidate_name}_{call.get_call_type_display()}_Transcript{ext}", c))

            if not zip_entries:
                raise Http404("No documents found for this candidate.")

            in_memory_zip = io.BytesIO()
            with zipfile.ZipFile(in_memory_zip, mode="w") as zipf:
                for arcname, content in zip_entries:
                    zipf.writestr(arcname, content)

            in_memory_zip.seek(0)
            response = StreamingHttpResponse(in_memory_zip, content_type="application/zip")
            response["Content-Disposition"] = f'attachment; filename="{candidate.candidate_name} All Documents.zip"'
            return response

        except JobApplicationDocument.DoesNotExist:
            raise Http404("One or more documents do not exist")
        except Exception as e:
            return HttpResponse(f'Error creating zip file: {str(e)}', status=404)


class ApplicationDocumentSectionsAPI(APIView):
    """
    Return a candidate's uploaded and signed documents grouped by category according to:
    1. Education Documents
    2. Personal Documents
    3. Last Organization Documents
    4. Resume and Feedback
    5. Knowcraft Documents:
       a. Joining Documents
       b. Service Agreement and ISMS
       c. BGV
       d. Offer Letter
       e. Welcome Note
    """
    permission_classes = [permissions.IsAuthenticated]

    DOCUMENT_SECTIONS = {
        # 1. Education Documents
        "tenth_certificate": "education_documents",
        "twelfth_certificate": "education_documents",
        "graduation_certificate": "education_documents",
        "post_graduation_certificate": "education_documents",
        "additional_certificate_1": "education_documents",
        "additional_certificate_2": "education_documents",
        "additional_certificate_3": "education_documents",

        # 2. Personal Documents
        "pan": "personal_documents",
        "aadhaar": "personal_documents",
        "photograph": "personal_documents",
        "passport": "personal_documents",
        "address_proof": "personal_documents",

        # 3. Last Organization Documents
        "offer_letter_1": "last_organization_documents",
        "offer_letter_2": "last_organization_documents",
        "experience_letter_1": "last_organization_documents",
        "experience_letter_2": "last_organization_documents",
        "salary_slip_1": "last_organization_documents",
        "salary_slip_2": "last_organization_documents",
        "salary_slip_3": "last_organization_documents",
        "bank_statement": "last_organization_documents",
        "relieving_letter": "last_organization_documents",
        "increment_letter": "last_organization_documents",
        "resignation_letter": "last_organization_documents",
        "resignation_acceptance": "last_organization_documents",

        # 5d. Offer Letter
        "salary_annexure": "offer_letter",
        "created_offer_letter": "offer_letter",
    }

    DOCUMENT_LABELS = {
        "tenth_certificate": "10th Marksheet/Certificate",
        "twelfth_certificate": "12th Marksheet/Certificate",
        "graduation_certificate": "Graduation Documents",
        "post_graduation_certificate": "Post-Graduation Documents",
        "additional_certificate_1": "Professional Certification 1",
        "additional_certificate_2": "Professional Certification 2",
        "additional_certificate_3": "Professional Certification 3",
        "pan": "PAN Card",
        "aadhaar": "Aadhaar Card",
        "photograph": "Passport Photograph",
        "passport": "Passport",
        "address_proof": "Address Proof / Other Identification",
        "offer_letter_1": "Offer Letter (Previous Employer 1)",
        "offer_letter_2": "Offer Letter (Previous Employer 2)",
        "experience_letter_1": "Experience Letter 1",
        "experience_letter_2": "Experience Letter 2",
        "salary_slip_1": "Salary Slip 1",
        "salary_slip_2": "Salary Slip 2",
        "salary_slip_3": "Salary Slip 3",
        "bank_statement": "Bank Statement",
        "relieving_letter": "Relieving Letter",
        "increment_letter": "Increment/Appraisal Letter",
        "resignation_letter": "Resignation Letter",
        "resignation_acceptance": "Resignation Acceptance",
        "salary_annexure": "Salary Annexure",
        "created_offer_letter": "Offer Letter",
    }

    def _file_url(self, request, file_field):
        return request.build_absolute_uri(file_field.url) if file_field else None

    def get(self, request, id):
        if request.user.role not in {"admin", "hr_manager", "hr"}:
            return Response(
                {"detail": "You do not have permission to view onboarding documents."},
                status=status.HTTP_403_FORBIDDEN,
            )

        application = get_object_or_404(
            JobApplication.objects.select_related("job"),
            id=id,
            job__company_id=request.user.company_id,
        )

        from slots.models import InterviewFeedback

        # Category 1: Education Documents
        education_docs = []
        # Category 2: Personal Documents
        personal_docs = []
        # Category 3: Last Organization Documents
        last_organization_docs = []
        # Category 4: Resume and Feedback
        resume_and_feedback_docs = []
        # Category 5: Knowcraft Documents (sub-folders)
        joining_docs = []
        service_agreement_isms_docs = []
        bgv_docs = []
        offer_letter_docs = []
        welcome_note_docs = []

        # ── 1, 2, 3: Files from JobApplicationDocument ──
        application_documents = JobApplicationDocument.objects.filter(
            job_application=application
        ).first()

        if application_documents:
            for model_field in application_documents._meta.get_fields():
                if not isinstance(model_field, FileField):
                    continue
                file_field = getattr(application_documents, model_field.name)
                if not file_field:
                    continue

                section = self.DOCUMENT_SECTIONS.get(model_field.name, "other")
                doc_item = {
                    "key": model_field.name,
                    "name": self.DOCUMENT_LABELS.get(model_field.name, file_field.name.rsplit("/", 1)[-1]),
                    "file_name": file_field.name.rsplit("/", 1)[-1],
                    "url": self._file_url(request, file_field),
                    "approved": getattr(
                        application_documents,
                        f"{model_field.name}_approved",
                        None,
                    ),
                }

                if section == "education_documents":
                    education_docs.append(doc_item)
                elif section == "personal_documents":
                    personal_docs.append(doc_item)
                elif section == "last_organization_documents":
                    last_organization_docs.append(doc_item)
                elif section == "offer_letter":
                    offer_letter_docs.append(doc_item)

        # ── 4: Resume and Feedback ──
        # Candidate Resume
        for field_name in ("resume", "resume_report"):
            file_field = getattr(application, field_name)
            if file_field:
                resume_and_feedback_docs.append({
                    "key": field_name,
                    "type": "resume",
                    "name": "Candidate Resume" if field_name == "resume" else "Candidate Resume Report",
                    "file_name": file_field.name.rsplit("/", 1)[-1],
                    "url": self._file_url(request, file_field),
                })

        # Interview Feedback Forms
        interview_feedbacks = InterviewFeedback.objects.filter(job_application=application).order_by("-interview_date")
        for fb in interview_feedbacks:
            round_display = fb.get_interview_round_display() if hasattr(fb, "get_interview_round_display") else (fb.interview_round or "Round")
            resume_and_feedback_docs.append({
                "id": str(fb.id),
                "key": f"interview_feedback_{fb.interview_round or 'round'}",
                "type": "interview_feedback",
                "name": f"Interview Feedback ({round_display})",
                "file_name": f"Interview_Feedback_{fb.interview_round or 'round'}_{application.candidate_name.replace(' ', '_')}.pdf",
                # PDF download URL — generates the full branded feedback PDF on demand
                "url": request.build_absolute_uri(f"/api/interview-feedback/{fb.id}/download-pdf/"),
                "round": fb.interview_round,
                "round_display": round_display,
                "interviewer_name": fb.interviewer_name or "-",
                "interview_date": fb.interview_date.strftime('%d-%b-%Y') if fb.interview_date else None,
                "selection_status": fb.is_selected,
                "round_avg_score": fb.get_round_avg(),
                "ratings": {
                    "communication":     fb.communication_rating,
                    "technical":         fb.technical_skill_rating,
                    "attitude":          fb.attitude_intent_rating,
                    "team_handling":     fb.team_handling_rating,
                    "stability":         fb.stability_rating,
                    "problem_solving":   fb.problem_solving_rating,
                    "analytical":        fb.analytical_thinking_rating,
                    "cultural_fit":      fb.cultural_fit_rating,
                    "competency":        fb.competency_rating,
                    "interpersonal":     fb.interpersonal_skills_rating,
                    "leadership":        fb.leadership_skills_rating,
                    "learning_agility":  fb.learning_agility_rating,
                },
            })

        # Approval Notes
        approval_notes = ApprovalNote.objects.filter(candidate=application).order_by("-created_at")
        for note in approval_notes:
            resume_and_feedback_docs.append({
                "id": str(note.id),
                "key": "approval_note",
                "type": "approval_note",
                "name": f"Approval Note ({note.get_status_display()})",
                "status": note.status,
                "manager_name": note.manager.name if note.manager else None,
                "manager_email": note.manager.email if note.manager else None,
                "created_at": note.created_at,
                "approved_at": note.approved_at,
                "rejected_at": note.rejected_at,
                "url": request.build_absolute_uri(f"/api/approval-note/{note.id}/download/"),
            })

        # Candidature Email Communications
        candidature_emails = EmailLog.objects.filter(candidate=application).order_by("-sent_at")
        for email_log in candidature_emails:
            resume_and_feedback_docs.append({
                "id": str(email_log.id),
                "key": "candidature_email",
                "type": "email_communication",
                "name": email_log.subject or f"Email: {email_log.event}",
                "subject": email_log.subject,
                "event": email_log.event,
                "recipient": email_log.recipient_email,
                "sent_at": email_log.sent_at,
                "status": email_log.status,
            })

        # ── 5: Knowcraft Documents ──
        # 5a. Joining Documents:
        joining_doc_types = {"FORM_2", "NOMINATION_INS", "FORM_F", "KRA", "FORM_11"}
        # 5b. Service Agreement and ISMS:
        sa_isms_doc_types = {"SA", "NDA", "BOND", "IT_ASSET", "UNDERTAKING", "ISMS_1", "ISMS_2", "HANDBOOK"}

        esign_documents = DocumentEsignTask.objects.filter(
            job_application=application
        ).order_by("created_at")

        for document in esign_documents:
            doc_item = {
                "id": str(document.id),
                "key": document.doc_type,
                "name": document.get_doc_type_display(),
                "status": document.status,
                "source_file_url": self._file_url(request, document.source_file),
                "signed_file_url": self._file_url(request, document.signed_file),
                "url": self._file_url(request, document.signed_file or document.source_file),
                "sent_at": document.sent_at,
                "signed_at": document.signed_at,
                "completed_at": document.completed_at,
            }
            if document.doc_type in joining_doc_types:
                joining_docs.append(doc_item)
            elif document.doc_type in sa_isms_doc_types:
                service_agreement_isms_docs.append(doc_item)
            else:
                joining_docs.append(doc_item)

        # Onboarding Form Attachments (Joining Checklist, etc.)
        onboarding_form = getattr(application, "onboarding_form", None)
        if onboarding_form:
            for attachment in onboarding_form.attachments.all():
                joining_docs.append({
                    "id": str(attachment.id),
                    "key": "onboarding_form_attachment",
                    "name": attachment.name or attachment.file.name.rsplit("/", 1)[-1],
                    "url": self._file_url(request, attachment.file),
                    "uploaded_at": attachment.uploaded_at,
                })

        # 5c. BGV (Background Verification Report)
        bgv_record = CandidateBGV.objects.filter(candidate=application).first()
        if bgv_record:
            # Always include the BGV record with full metadata so the frontend
            # can show status, check-level breakdowns, and the report link.
            safe_name = (application.candidate_name or "candidate").replace(" ", "_")
            bgv_item = {
                "id": str(bgv_record.id),
                "key": "bgv_report",
                "type": "bgv_report",
                "name": "Background Verification Report",
                "file_name": f"BGV_Report_{safe_name}.pdf",
                # source tells the frontend whether this is an external link or
                # a locally-stored file so it can open/download correctly.
                "source": "external_url",
                "url": bgv_record.report_url or None,
                "status": bgv_record.status,
                "status_display": bgv_record.get_status_display() if bgv_record.status else None,
                "ongrid_individual_id": bgv_record.ongrid_individual_id,
                "initiated_at": bgv_record.initiated_at,
                "completed_at": bgv_record.completed_at,
                "remarks": bgv_record.remarks,
                # Per-check statuses — only include checks that were actually requested
                "checks": {
                    k: v for k, v in {
                        "address_verification": bgv_record.av_status,
                        "bank_account_verification": bgv_record.bav_status,
                        "court_check": bgv_record.cc_status,
                        "court_record_verification": bgv_record.ccrv_status,
                        "criminal_verification": bgv_record.cvv_status,
                        "driving_licence": bgv_record.dlv_status,
                        "drug_test": bgv_record.drg_status,
                        "education_verification": bgv_record.eduv_status,
                        "employment_verification": bgv_record.empv_status,
                        "employee_reference": bgv_record.eref_status,
                        "pan_verification": bgv_record.panv_status,
                        "passport_verification": bgv_record.ppv_status,
                    }.items()
                    if v and v != "NOT_REQUESTED"
                },
            }
            bgv_docs.append(bgv_item)

        # 5d. Offer Letter
        offer_documents = OfferDocument.objects.filter(
            application=application
        ).order_by("created_at")
        for document in offer_documents:
            if document.signed_file:
                offer_letter_docs.append({
                    "id": str(document.id),
                    "key": "signed_offer",
                    "name": "Signed Offer Letter",
                    "status": document.status,
                    "url": self._file_url(request, document.signed_file),
                    "signed_at": document.signed_at,
                    "completed_at": document.completed_at,
                })

        offer_emails = EmailLog.objects.filter(
            candidate=application
        ).filter(
            Q(event__icontains="offer") |
            Q(event__icontains="annexure") |
            Q(event__icontains="salary") |
            Q(subject__icontains="offer") |
            Q(subject__icontains="salary") |
            Q(subject__icontains="annexure")
        ).order_by("-sent_at")

        for o_email in offer_emails:
            offer_letter_docs.append({
                "id": str(o_email.id),
                "key": "offer_salary_email",
                "type": "email",
                "name": o_email.subject,
                "subject": o_email.subject,
                "event": o_email.event,
                "sent_at": o_email.sent_at,
                "status": o_email.status,
            })

        # 5e. Welcome Note
        welcome_emails = EmailLog.objects.filter(
            candidate=application
        ).filter(
            Q(event__icontains="welcome") |
            Q(subject__icontains="welcome")
        ).order_by("-sent_at")

        for w_email in welcome_emails:
            welcome_note_docs.append({
                "id": str(w_email.id),
                "key": "welcome_email",
                "type": "email",
                "name": w_email.subject,
                "subject": w_email.subject,
                "event": w_email.event,
                "sent_at": w_email.sent_at,
                "status": w_email.status,
            })

        for call in application.onboarding_calls.all():
            if call.transcript_file:
                welcome_note_docs.append({
                    "id": str(call.id),
                    "key": f"{call.call_type}_transcript",
                    "name": f"{call.get_call_type_display()} transcript",
                    "url": self._file_url(request, call.transcript_file),
                })

        # Build complete sections dictionary (both structured and legacy-compatible)
        sections = {
            # Structured categories matching requested specification
            "education_documents": education_docs,
            "personal_documents": personal_docs,
            "last_organization_documents": last_organization_docs,
            "resume_and_feedback": resume_and_feedback_docs,
            "knowcraft_documents": {
                "joining_documents": joining_docs,
                "service_agreement_and_isms": service_agreement_isms_docs,
                "bgv": bgv_docs,
                "offer_letter": offer_letter_docs,
                "welcome_note": welcome_note_docs,
            },

            # Backward-compatible keys for existing clients & test suites
            "education": education_docs,
            "personal": personal_docs,
            "employment": last_organization_docs,
            "experience": [d for d in last_organization_docs if any(k in d.get("key", "") for k in ["experience", "offer", "relieving", "increment"])],
            "candidate_profile": [d for d in resume_and_feedback_docs if "resume" in d.get("key", "")],
            "bgv": bgv_docs,
            "offers": offer_letter_docs,
            "onboarding": [d for d in (joining_docs + service_agreement_isms_docs + welcome_note_docs) if d.get("key") not in {"report", "bgv_report"}],
            "other": [],
        }

        # Structured tree array representation for frontends rendering folder/tree views
        folders = [
            {
                "id": "1",
                "name": "1. Education Documents",
                "key": "education_documents",
                "documents": education_docs,
            },
            {
                "id": "2",
                "name": "2. Personal Documents",
                "key": "personal_documents",
                "documents": personal_docs,
            },
            {
                "id": "3",
                "name": "3. Last Organization Documents",
                "key": "last_organization_documents",
                "documents": last_organization_docs,
            },
            {
                "id": "4",
                "name": "4. Resume and Feedback",
                "key": "resume_and_feedback",
                "documents": resume_and_feedback_docs,
            },
            {
                "id": "5",
                "name": "5. Knowcraft Documents",
                "key": "knowcraft_documents",
                "subfolders": [
                    {
                        "id": "5a",
                        "name": "a. Joining Documents",
                        "key": "joining_documents",
                        "documents": joining_docs,
                    },
                    {
                        "id": "5b",
                        "name": "b. Service Agreement and ISMS",
                        "key": "service_agreement_and_isms",
                        "documents": service_agreement_isms_docs,
                    },
                    {
                        "id": "5c",
                        "name": "c. BGV",
                        "key": "bgv",
                        "documents": bgv_docs,
                    },
                    {
                        "id": "5d",
                        "name": "d. Offer Letter",
                        "key": "offer_letter",
                        "documents": offer_letter_docs,
                    },
                    {
                        "id": "5e",
                        "name": "e. Welcome Note",
                        "key": "welcome_note",
                        "documents": welcome_note_docs,
                    },
                ],
            },
        ]

        return Response(
            {
                "candidate": {
                    "id": str(application.id),
                    "name": application.candidate_name,
                },
                "folders": folders,
                "sections": sections,
            },
            status=status.HTTP_200_OK,
        )


class DownloadApprovalNoteAPIView(APIView):
    """
    Download a full branded Approval Note PDF for a given ApprovalNote ID.
    The PDF mirrors the approval email — Candidate Details, Interview Rounds
    (interviewers + scores), Offer & Other Details, and approval status banner.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, id):
        note = get_object_or_404(ApprovalNote, id=id)
        try:
            from onboarding.utils.pdf_maker import generate_approval_note_pdf
            filename, pdf_bytes, mime = generate_approval_note_pdf(note)
            inline_param = (
                request.query_params.get("inline") or request.query_params.get("preview") or ""
            ).lower()
            disposition = "inline" if inline_param in ("1", "true", "yes") else "attachment"
            response = HttpResponse(pdf_bytes, content_type=mime)
            response['Content-Disposition'] = f'{disposition}; filename="{filename}"'
            return response
            
        except Exception as e:
            logger.exception("Failed to generate ApprovalNote PDF for note %s", id)
            # Fallback to JSON if PDF generation fails
            import json
            data = {
                "id": str(note.id),
                "candidate_name": note.candidate.candidate_name if note.candidate else None,
                "manager": note.manager.name if note.manager else None,
                "created_by": note.created_by.name if note.created_by else None,
                "status": note.status,
                "payload": note.payload,
            }
            resp = HttpResponse(json.dumps(data, indent=4), content_type='application/json')
            resp['Content-Disposition'] = (
                f'attachment; filename="approval_note_'
                f'{(note.candidate.candidate_name if note.candidate else "unknown").replace(" ","_")}.json"'
            )
            return resp


class DownloadInterviewFeedbackPDFAPIView(APIView):
    """
    Download a detailed Interview Feedback PDF for a given InterviewFeedback ID.
    The PDF includes: round metadata, colour-coded rating bars with remarks for
    every dimension, candidate profile fields (CTC, notice period, etc.), and
    qualitative notes (strengths, improvements, cultural fit, comments).
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, feedback_id):
        from slots.models import InterviewFeedback
        fb = get_object_or_404(InterviewFeedback, id=feedback_id)

        try:
            from onboarding.utils.pdf_maker import generate_interview_feedback_pdf
            filename, pdf_bytes, mime = generate_interview_feedback_pdf(fb)
            response = HttpResponse(pdf_bytes, content_type=mime)
            response['Content-Disposition'] = f'attachment; filename="{filename}"'
            return response
        except Exception as e:
            logger.error(f"Interview feedback PDF generation failed for {feedback_id}: {e}")
            return Response(
                {"error": f"Failed to generate PDF: {e}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

class EmailLogViewSet(ReadOnlyModelViewSet):
    """
    API View to list all emails sent out from the system.
    Supports filtering by email, event, status, type, candidate, name, and subject.
    """
    queryset = EmailLog.objects.select_related('candidate').order_by('-sent_at')
    serializer_class = EmailLogSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        # Only HR/Admin can see email audit logs
        if user.role != 'admin':
            return EmailLog.objects.none()

        qs = super().get_queryset()

        # General search (candidate name, subject, or recipient email)
        search = self.request.query_params.get("search")
        if search:
            search = search.strip()
            qs = qs.filter(
                Q(candidate__candidate_name__icontains=search) |
                Q(subject__icontains=search) |
                Q(recipient_email__icontains=search)
            )

        # Search specifically by candidate name
        name = self.request.query_params.get("name") or self.request.query_params.get("candidate_name")
        if name:
            qs = qs.filter(candidate__candidate_name__icontains=name.strip())

        # Search specifically by subject
        subject = self.request.query_params.get("subject")
        if subject:
            qs = qs.filter(subject__icontains=subject.strip())

        recipient = self.request.query_params.get("recipient_email")
        if recipient:
            qs = qs.filter(recipient_email__icontains=recipient.strip())

        event = self.request.query_params.get("event")
        if event:
            qs = qs.filter(event=event)

        status_val = self.request.query_params.get("status")
        if status_val:
            qs = qs.filter(status=status_val)

        email_type = self.request.query_params.get("email_type")
        if email_type:
            qs = qs.filter(email_type=email_type)
            
        candidate_id = self.request.query_params.get("candidate_id")
        if candidate_id:
            qs = qs.filter(candidate_id=candidate_id)

        return qs


class WhatsAppLogViewSet(ReadOnlyModelViewSet):
    """
    API View to list all WhatsApp messages sent out from the system.
    Supports filtering by phone, event, status, candidate, and name.
    """
    queryset = WhatsAppLog.objects.select_related('candidate').order_by('-sent_at')
    serializer_class = WhatsAppLogSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        # Only HR/Admin can see audit logs
        if user.role != 'admin':
            return WhatsAppLog.objects.none()

        qs = super().get_queryset()

        # General search (candidate name, message text, or recipient phone)
        search = self.request.query_params.get("search")
        if search:
            search = search.strip()
            qs = qs.filter(
                Q(candidate__candidate_name__icontains=search) |
                Q(message_text__icontains=search) |
                Q(recipient_phone__icontains=search)
            )

        name = self.request.query_params.get("name") or self.request.query_params.get("candidate_name")
        if name:
            qs = qs.filter(candidate__candidate_name__icontains=name.strip())

        phone = self.request.query_params.get("phone") or self.request.query_params.get("recipient_phone")
        if phone:
            qs = qs.filter(recipient_phone__icontains=phone.strip())

        event = self.request.query_params.get("event")
        if event:
            qs = qs.filter(event__iexact=event.strip())

        status_val = self.request.query_params.get("status")
        if status_val:
            qs = qs.filter(status=status_val.strip())

        candidate_id = self.request.query_params.get("candidate") or self.request.query_params.get("candidate_id")
        if candidate_id:
            qs = qs.filter(candidate_id=candidate_id)

        return qs

def sync_team_manager(application, team_manager_raw=None):
    """
    Syncs Team Manager between OnboardingForm and JobApplication:
    - OnboardingForm has a single field `team_manager` (which can be either an email OR a name, not both).
    - If team_manager_raw contains '@', it syncs ONLY to JobApplication.team_manager_email.
    - If team_manager_raw does NOT contain '@', it syncs ONLY to JobApplication.team_manager_name.
    - Only the matching field is updated; the other field is untouched.
    """
    if not application or not team_manager_raw:
        return

    raw = str(team_manager_raw).strip()
    if not raw:
        return

    if "@" in raw:
        if getattr(application, "team_manager_email", None) != raw:
            application.team_manager_email = raw
            application.save(update_fields=["team_manager_email"])
    else:
        if getattr(application, "team_manager_name", None) != raw:
            application.team_manager_name = raw
            application.save(update_fields=["team_manager_name"])

    # Sync back to OnboardingForm if present
    try:
        from onboarding.models import OnboardingForm
        ob_form = OnboardingForm.objects.filter(job_application=application).first()
        if ob_form and ob_form.team_manager != raw:
            ob_form.team_manager = raw
            ob_form.save(update_fields=["team_manager"])
    except Exception:
        pass


# --- Onboarding Post-Joining APIs ---

class InitiateOnboardingAPI(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        """Retrieve the existing onboarding form for an application, if one exists."""
        application = get_object_or_404(JobApplication, id=id)
        from onboarding.models import OnboardingForm
        try:
            form = application.onboarding_form
        except OnboardingForm.DoesNotExist:
            return Response(
                {"detail": "Onboarding form not yet submitted for this application."},
                status=status.HTTP_404_NOT_FOUND,
            )

        data = {
            "onboarding_form_id": str(form.id),
            "assets": form.assets,
            "site": form.site,
            "subject": form.subject,
            "first_name": form.first_name,
            "last_name": form.last_name,
            "personal_email_id": form.personal_email_id,
            "contact_number": form.contact_number,
            "joining_date": str(form.joining_date) if form.joining_date else None,
            "designation": form.designation,
            "department": form.department,
            "employee_category": form.employee_category,
            "center_office_location": form.center_office_location,
            "mode_for_collecting_assets": form.mode_for_collecting_assets,
            "team_manager": form.team_manager or application.team_manager_email or application.team_manager_name,
            "work_from": form.work_from,
            "crafter_id": form.crafter_id,
            "emails_to_notify": form.emails_to_notify,
            "current_address": form.current_address,
            "description": form.description,
            "custom_notes": form.custom_notes,
            "ticket_ref": form.ticket_ref,
            "submitted_by": str(form.submitted_by_id) if form.submitted_by_id else None,
            "created_at": form.created_at.isoformat() if form.created_at else None,
            # Requester details
            "requester_id": form.requester_id,
            "requester_name": form.requester_name,
            "requester_email_id": form.requester_email_id,
            # Attachments
            "attachments": [
                {
                    "id": str(att.id),
                    "name": att.name or att.file.name,
                    "url": request.build_absolute_uri(att.file.url) if att.file else None,
                    "size": att.size,
                    "uploaded_at": att.uploaded_at.isoformat() if att.uploaded_at else None,
                }
                for att in form.attachments.all()
            ],
        }
        return Response(data, status=status.HTTP_200_OK)

    def post(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        
        # Extract full form data as per the ME onboarding form
        form_data = {
            "assets": request.data.get("assets"),
            "site": request.data.get("site"),
            "subject": request.data.get("subject"),
            "first_name": request.data.get("first_name"),
            "last_name": request.data.get("last_name"),
            "personal_email_id": request.data.get("personal_email_id"),
            "contact_number": request.data.get("contact_number"),
            "joining_date": request.data.get("joining_date"),
            "designation": request.data.get("designation"),
            "department": request.data.get("department"),
            "employee_category": request.data.get("employee_category"),
            "center_office_location": request.data.get("center_office_location"),
            "mode_for_collecting_assets": request.data.get("mode_for_collecting_assets"),
            "team_manager": request.data.get("team_manager"),
            "work_from": request.data.get("work_from"),
            "crafter_id": request.data.get("crafter_id"),
            "emails_to_notify": request.data.get("emails_to_notify"),
            "current_address": request.data.get("current_address"),
            "description": request.data.get("description"),
            "custom_notes": request.data.get("custom_notes", ""),
            "requester_email_id": request.data.get("requester_email_id"),
            "requester_name": request.data.get("requester_name"),
            "requester_id": request.data.get("requester_id"),
            "attachment_files": request.FILES.getlist("attachments"),
        }
        
        try:
            from onboarding.models import OnboardingForm

            # ── Zoho ManageEngine integration (commented out — re-enable when ME is configured) ──
            # from onboarding.utils.zoho_manageengine import ManageEngineClient
            # me_client = ManageEngineClient()
            # ticket_id = me_client.create_onboarding_ticket(application, form_data=form_data)
            #
            # if ticket_id:
            #     application.it_ticket_ref = ticket_id
            #     application.save(update_fields=['it_ticket_ref'])
            #
            #     OnboardingForm.objects.update_or_create(
            #         job_application=application,
            #         defaults={
            #             'submitted_by': request.user if request.user.is_authenticated else None,
            #             'ticket_ref': ticket_id,
            #             **{k: v for k, v in form_data.items() if k != 'custom_notes'},
            #             'custom_notes': form_data.get('custom_notes', ''),
            #         }
            #     )
            #
            #     from onboarding.utils.notifications import notify_internal
            #     notify_internal(application, 'it_team_ticket_created')
            #
            #     return Response({
            #         "message": "Onboarding initiated and IT ticket created successfully.",
            #         "ticket_id": ticket_id
            #     }, status=status.HTTP_200_OK)
            # else:
            #     return Response({"error": "Failed to create IT ticket."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            # ── End Zoho ManageEngine block ────────────────────────────────────────────────────────

            # Persist the onboarding form data to DB
            db_fields = {
                k: v for k, v in form_data.items()
                if k != 'attachment_files'
            }
            onboarding_form, created = OnboardingForm.objects.update_or_create(
                job_application=application,
                defaults={
                    'submitted_by': request.user if request.user.is_authenticated else None,
                    'ticket_ref': None,  # Will be populated when ManageEngine integration is re-enabled
                    **db_fields,
                }
            )

            # Save uploaded file attachments
            from onboarding.models import OnboardingFormAttachment
            for upload in form_data.get('attachment_files') or []:
                OnboardingFormAttachment.objects.create(
                    onboarding_form=onboarding_form,
                    file=upload,
                    name=upload.name,
                    size=upload.size,
                )

            # Sync team manager from onboarding form to job application (email or name only)
            sync_team_manager(
                application,
                team_manager_raw=form_data.get("team_manager"),
            )

            # Send admin notification email with full form details
            try:
                _send_onboarding_form_admin_email(application, form_data, request.user)
            except Exception as email_err:
                logger.warning(f"Admin email failed for onboarding form {application.id}: {email_err}")

            return Response({
                "message": "Onboarding form saved successfully. Admin team has been notified.",
                "onboarding_form_id": str(onboarding_form.id),
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"Error initiating onboarding for {application.id}: {e}")
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def patch(self, request, id):
        """
        Partially update an existing onboarding form.
        Only the fields present in the request body are updated.
        Does NOT re-send the admin notification email.
        """
        application = get_object_or_404(JobApplication, id=id)
        from onboarding.models import OnboardingForm

        try:
            form = application.onboarding_form
        except OnboardingForm.DoesNotExist:
            return Response(
                {"detail": "No onboarding form found. Use POST to create one first."},
                status=status.HTTP_404_NOT_FOUND,
            )

        UPDATABLE_FIELDS = [
            "assets", "site", "subject", "first_name", "last_name",
            "personal_email_id", "contact_number", "joining_date",
            "designation", "department", "employee_category",
            "center_office_location", "mode_for_collecting_assets",
            "team_manager", "work_from", "crafter_id",
            "emails_to_notify", "current_address", "description", "custom_notes",
            # Requester details
            "requester_id", "requester_name", "requester_email_id",
        ]

        changed_fields = []
        for field in UPDATABLE_FIELDS:
            if field in request.data:
                setattr(form, field, request.data[field])
                changed_fields.append(field)

        if not changed_fields:
            return Response(
                {"detail": "No updatable fields provided in the request body."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        form.save(update_fields=changed_fields)
        logger.info(
            f"Onboarding form {form.id} updated by {getattr(request.user, 'email', '?')} "
            f"for application {application.id}. Fields: {changed_fields}"
        )

        # Sync team manager if provided in update payload (email or name only)
        if "team_manager" in request.data:
            sync_team_manager(
                application,
                team_manager_raw=form.team_manager,
            )

        # Dispatch email as New IT Ticket Request on form update
        try:
            full_form_data = {
                "assets": form.assets,
                "site": form.site,
                "subject": form.subject,
                "first_name": form.first_name,
                "last_name": form.last_name,
                "personal_email_id": form.personal_email_id,
                "contact_number": form.contact_number,
                "joining_date": form.joining_date,
                "designation": form.designation,
                "department": form.department,
                "employee_category": form.employee_category,
                "center_office_location": form.center_office_location,
                "mode_for_collecting_assets": form.mode_for_collecting_assets,
                "team_manager": form.team_manager,
                "work_from": form.work_from,
                "crafter_id": form.crafter_id,
                "emails_to_notify": form.emails_to_notify,
                "current_address": form.current_address,
                "description": form.description,
                "custom_notes": form.custom_notes,
                "requester_id": form.requester_id,
                "requester_name": form.requester_name,
                "requester_email_id": form.requester_email_id,
            }
            _send_onboarding_form_admin_email(application, full_form_data, request.user, is_update=True)
        except Exception as email_err:
            logger.warning(f"IT ticket email failed on onboarding form update for {application.id}: {email_err}")

        return Response({
            "message": "Onboarding form updated successfully and IT ticket request email sent.",
            "onboarding_form_id": str(form.id),
            "updated_fields": changed_fields,
        }, status=status.HTTP_200_OK)

def _send_onboarding_form_admin_email(application, form_data, submitted_by, is_update=False):
    """
    Sends a rich HTML summary email to the IT / admin team when
    an onboarding form is submitted or updated as an IT ticket request.
    """
    from accounts.models import User
    from onboarding.utils.sender import send_email
    from onboarding.utils.templates import NOTIFY_INTERNAL_HTML_TEMPLATES
    import logging
    _logger = logging.getLogger(__name__)

    # admin_emails = list(
    #     User.objects.filter(role='admin')
    #     .exclude(email__isnull=True)
    #     .exclude(email='')
    #     .values_list('email', flat=True)
    # )
    
    # if not admin_emails:
    #     _logger.warning(f"No admin users found to notify for onboarding form of {application.candidate_name}")
    #     return

    admin_emails = []
    if getattr(settings, 'ONBOARDING_DEBUG_MINUTES', False):
        admin_emails = ["zeelsh@jmsadvisory.in"]
    else:
        admin_emails = ["itsupport@knowcraft.in"]

    # Also send to all addresses listed in the onboarding form's "emails_to_notify" field
    raw_notify = form_data.get('emails_to_notify') or ''
    extra_emails = [e.strip() for e in raw_notify.replace(';', ',').split(',') if e.strip()]
    for addr in extra_emails:
        if addr not in admin_emails:
            admin_emails.append(addr)

    template_base = NOTIFY_INTERNAL_HTML_TEMPLATES.get('onboarding_form_submitted', '')
    submitted_by_name = getattr(submitted_by, 'name', None) or getattr(submitted_by, 'email', 'HR Team')

    def _fmt(val):
        if val is None or val == '':
            return '—'
        return str(val)

    template = template_base.format(
        candidate=application,
        submitted_by_name=submitted_by_name,
        first_name=_fmt(form_data.get('first_name')),
        last_name=_fmt(form_data.get('last_name')),
        personal_email_id=_fmt(form_data.get('personal_email_id')),
        contact_number=_fmt(form_data.get('contact_number')),
        joining_date=_fmt(form_data.get('joining_date')),
        designation=_fmt(form_data.get('designation')),
        department=_fmt(form_data.get('department')),
        employee_category=_fmt(form_data.get('employee_category')),
        center_office_location=_fmt(form_data.get('center_office_location')),
        mode_for_collecting_assets=_fmt(form_data.get('mode_for_collecting_assets')),
        team_manager=_fmt(form_data.get('team_manager')),
        work_from=_fmt(form_data.get('work_from')),
        crafter_id=_fmt(form_data.get('crafter_id')),
        emails_to_notify=_fmt(form_data.get('emails_to_notify')),
        current_address=_fmt(form_data.get('current_address')),
        description=_fmt(form_data.get('description')),
        custom_notes=_fmt(form_data.get('custom_notes')),
        site=_fmt(form_data.get('site')),
        assets=_fmt(form_data.get('assets')),
    )

    subject = f"New Onboarding Form Submitted – {application.candidate_name}"
    body = (
        f"Onboarding form submitted for {application.candidate_name} "
        f"(Joining: {form_data.get('joining_date', 'N/A')})."
    )
    event_name = "onboarding_form_submitted"

    if is_update:
        template = (
            template
            .replace("New Onboarding Form Submitted", "Onboarding Form Updated")
            .replace("Onboarding Form Submitted", "Onboarding Form Updated")
            .replace("has been submitted", "has been updated")
            .replace("submitted by", "updated by")
        )
        subject = f"Onboarding Form Updated – {application.candidate_name}"
        body = (
            f"Onboarding form updated for {application.candidate_name} "
            f"(Joining: {form_data.get('joining_date', 'N/A')})."
        )
        event_name = "onboarding_form_updated"

    for email in admin_emails:
        send_email(
            to=email,
            subject=subject,
            text=body,
            template=template,
            event=event_name,
            email_type="internal",
            candidate=application,
        )

class ResolveEscalationAPI(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def patch(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        application.is_escalated = False
        application.save(update_fields=['is_escalated'])
        return Response({"message": "Escalation resolved successfully"}, status=status.HTTP_200_OK)

class SearchTeamsUsersAPI(APIView):
    permission_classes = [permissions.AllowAny]
    
    def get(self, request):
        query = request.query_params.get("query", "")
        try:
            from slots.graph import get_graph_token
            import requests
            token = get_graph_token()
            url = "https://graph.microsoft.com/v1.0/users"
            headers = {"Authorization": f"Bearer {token}"}
            params = {
                "$select": "id,displayName,mail,userPrincipalName",
                "$top": "50"
            }
            if query:
                params["$filter"] = f"startswith(displayName,'{query}') or startswith(mail,'{query}')"
                
            r = requests.get(url, headers=headers, params=params)
            if not r.ok:
                return Response({"error": "Failed to fetch users from MS Graph", "details": r.text}, status=r.status_code)
                
            return Response(r.json().get("value", []), status=status.HTTP_200_OK)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

class AssignBuddyAPI(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def patch(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        
        technical_buddy_email = request.data.get('technical_buddy_email')
        technical_buddy_name = request.data.get('technical_buddy_name')
        cultural_buddy_email = request.data.get('cultural_buddy_email')
        cultural_buddy_name = request.data.get('cultural_buddy_name')
        
        update_fields = []
        if technical_buddy_email and technical_buddy_name:
            application.technical_buddy_email = technical_buddy_email
            application.technical_buddy_name = technical_buddy_name
            update_fields.extend(['technical_buddy_email', 'technical_buddy_name'])
        
        if cultural_buddy_email and cultural_buddy_name:
            application.cultural_buddy_email = cultural_buddy_email
            application.cultural_buddy_name = cultural_buddy_name
            update_fields.extend(['cultural_buddy_email', 'cultural_buddy_name'])
            
        application.emp_account_active = True
        if 'emp_account_active' not in update_fields:
            update_fields.append('emp_account_active')
            
        if update_fields:
            application.save(update_fields=update_fields)
        
        # Send buddy emails — one combined email to candidate, buddies CC'd
        try:
            from onboarding.utils.sender import send_email
            from onboarding.utils.templates import NOTIFY_INTERNAL_HTML_TEMPLATES

            candidate_buddy_template = NOTIFY_INTERNAL_HTML_TEMPLATES.get('candidate_buddy_info', '<p>Buddy info.</p>')

            # Build CC list from both assigned buddies
            buddy_cc = [e for e in [technical_buddy_email, cultural_buddy_email] if e]

            # ── Single email to Candidate, both buddies in CC ─────────────────
            candidate_email_addr = application.work_email or application.candidate_email
            if candidate_email_addr and buddy_cc:
                send_email(
                    to=candidate_email_addr,
                    subject="Buddy Program | Knowcraft Analytics",
                    text="We are pleased to introduce your buddies who will help you settle in at Knowcraft.",
                    template=candidate_buddy_template.format(
                        candidate=application,
                        technical_buddy_name=application.technical_buddy_name or "—",
                        technical_buddy_email=application.technical_buddy_email or "—",
                        cultural_buddy_name=application.cultural_buddy_name or "—",
                        cultural_buddy_email=application.cultural_buddy_email or "—",
                    ),
                    cc=buddy_cc,
                    event="buddy_assigned",
                    email_type="candidate",
                    candidate=application
                )

            # ── Work email reminder if not set (only for active onboarding candidates) ─
            if not application.work_email and hasattr(application, 'onboarding_form'):
                try:
                    from onboarding.utils.notifications import notify_internal
                    notify_internal(application, "work_email_reminder")
                except Exception as we:
                    logger.warning(f"Could not send work_email_reminder: {we}")

        except Exception as e:
            logger.error(f"Error in buddy assignment emails for {application.candidate_name}: {e}")

        return Response({"message": "Buddies assigned successfully"}, status=status.HTTP_200_OK)

BINARY_OPTIONS = ["agree", "disagree"]
LIKERT_OPTIONS = ["strongly_agree", "agree", "neutral", "disagree", "strongly_disagree"]
RECOMMEND_OPTIONS = ["yes", "no", "not_sure"]

CANDIDATE_SURVEY_STRUCTURE = {
    "title": "30-Day Onboarding Experience Survey",
    "purpose": "To understand Crafter's onboarding experience and identify opportunities to improve the new hire journey.",
    "rating_info": "Each statement can be rated as: Agree or Disagree.",
    "sections": [
        {
            "id": 1,
            "title": "Section 1: Pre-Joining Experience",
            "questions": [
                {"id": 1, "type": "binary", "text": "The communication provided before my joining date was timely and clear."},
                {"id": 2, "type": "binary", "text": "I received all necessary information before my first day."},
                {"id": 3, "type": "binary", "text": "HR was responsive to my queries during the pre-joining process."},
            ]
        },
        {
            "id": 2,
            "title": "Section 2: Joining Day Experience",
            "questions": [
                {"id": 4, "type": "binary", "text": "My first day was well-organized and welcoming."},
                {"id": 5, "type": "binary", "text": "I had access to the required assets and resources on time."},
                {"id": 6, "type": "binary", "text": "The joining formalities and documentation process were smooth."},
            ]
        },
        {
            "id": 3,
            "title": "Section 3: Role & Expectations",
            "questions": [
                {"id": 7, "type": "binary", "text": "My role and responsibilities were clearly explained."},
                {"id": 8, "type": "binary", "text": "I understand how my work contributes to the team's goals."},
            ]
        },
        {
            "id": 4,
            "title": "Section 4: Training & Support",
            "questions": [
                {"id": 9,  "type": "binary", "text": "The onboarding and training sessions were useful."},
                {"id": 10, "type": "binary", "text": "The training provided was adequate for me to perform my job effectively."},
                {"id": 11, "type": "binary", "text": "I know whom to approach when I need support or guidance."},
                {"id": 12, "type": "binary", "text": "The onboarding materials and resources were helpful."},
            ]
        },
        {
            "id": 5,
            "title": "Section 5: Manager & Team Integration",
            "questions": [
                {"id": 13, "type": "binary", "text": "My manager / Trainers has been available and supportive during my onboarding and training period."},
                {"id": 14, "type": "binary", "text": "I receive regular guidance and feedback from my manager."},
                {"id": 15, "type": "binary", "text": "My team has been welcoming and supportive."},
                {"id": 16, "type": "binary", "text": "I feel comfortable asking questions and seeking help when needed."},
            ]
        },
        {
            "id": 6,
            "title": "Section 6: Culture & Work Environment",
            "questions": [
                {"id": 17, "type": "binary", "text": "I have gained a good understanding of the company's culture and values."},
                {"id": 18, "type": "binary", "text": "I feel included and connected with my team."},
                {"id": 19, "type": "binary", "text": "The work environment supports my learning and growth."},
            ]
        },
        {
            "id": 7,
            "title": "Section 7: Overall Experience",
            "questions": [
                {"id": 20, "type": "binary", "text": "Overall, I am satisfied with my onboarding experience."},
                {"id": 21, "type": "binary", "text": "The organization has helped me settle into my role effectively."},
                {"id": 22, "type": "binary", "text": "I can see myself building a successful career here."},
                {"id": 23, "type": "binary", "text": "I would recommend this organization to prospective employees."},
            ]
        },
        {
            "id": 8,
            "title": "Open-Ended Questions",
            "questions": [
                {"id": 24, "type": "text", "text": "What could we have done differently to improve your onboarding experience?"},
                {"id": 25, "type": "text", "text": "Any other comments or suggestions?"},
            ]
        },
    ],
    "options": {
        "binary": BINARY_OPTIONS,
    }
}

SURVEY_90_DAY_STRUCTURE = {
    "title": "90-Day Onboarding Survey",
    "sections": [
        {
            "id": 1,
            "title": "Role Clarity & Expectations",
            "questions": [
                {"id": 1, "type": "likert", "text": "I clearly understand my role and key responsibilities."},
                {"id": 2, "type": "likert", "text": "My goals and performance expectations were clearly communicated."},
                {"id": 3, "type": "likert", "text": "I understand how my role contributes to the team and organization's objectives."},
            ]
        },
        {
            "id": 2,
            "title": "Training & Resources",
            "questions": [
                {"id": 4, "type": "likert", "text": "The onboarding training prepared me to perform my role effectively."},
                {"id": 5, "type": "likert", "text": "I received timely access to the required tools, systems, and resources."},
                {"id": 6, "type": "likert", "text": "The learning materials and documentation were useful and accessible."},
            ]
        },
        {
            "id": 3,
            "title": "Manager & Team Support",
            "questions": [
                {"id": 7, "type": "likert", "text": "My manager provided adequate guidance and support during my first 90 days."},
                {"id": 8, "type": "likert", "text": "Regular check-ins and feedback helped me adjust to my role."},
                {"id": 9, "type": "likert", "text": "My team has been welcoming, collaborative, and supportive."},
            ]
        },
        {
            "id": 4,
            "title": "Culture & Engagement",
            "questions": [
                {"id": 10, "type": "likert", "text": "I feel welcomed and included in the organization."},
                {"id": 11, "type": "likert", "text": "I understand and align with the company's values and culture."},
                {"id": 12, "type": "likert", "text": "I feel comfortable sharing ideas or asking questions."},
            ]
        },
        {
            "id": 5,
            "title": "Overall Experience",
            "questions": [
                {"id": 13, "type": "likert", "text": "Overall, my onboarding experience met my expectations."},
                {"id": 14, "type": "likert", "text": "I feel confident in my ability to succeed in my role going forward."},
            ]
        },
        {
            "id": 6,
            "title": "Feedback",
            "questions": [
                {"id": 15, "type": "text", "text": "What aspects of the onboarding process worked well for you?"},
                {"id": 16, "type": "text", "text": "What challenges did you face during your first 90 days?"},
                {"id": 17, "type": "text", "text": "What improvements would you suggest for future onboarding programs?"},
                {"id": 18, "type": "text", "text": "Is there any additional support or training you feel would help you perform better?"},
            ]
        },
        {
            "id": 7,
            "title": "Final Question",
            "questions": [
                {"id": 19, "type": "recommend", "text": "Would you recommend this organization as a good place to work based on your onboarding experience?"},
            ]
        },
    ],
    "options": {
        "likert": LIKERT_OPTIONS,
        "recommend": RECOMMEND_OPTIONS,
    }
}


HOD_SURVEY_STRUCTURE_JUNIOR = {
    "title": "HOD Survey (Below Assistant Manager)",
    "sections": [
        {
            "id": 1,
            "title": "Core Assessment",
            "questions": [
                {
                    "id": 1,
                    "type": "binary",
                    "text": "The Crafter has adapted well to the team and work environment."
                },
                {
                    "id": 2,
                    "type": "binary",
                    "text": "The Crafter demonstrates a positive attitude and willingness to learn."
                },
                {
                    "id": 3,
                    "type": "binary",
                    "text": "The Crafter understands their role and responsibilities."
                },
                {
                    "id": 4,
                    "type": "binary",
                    "text": "The Crafter completes assigned tasks effectively and on time."
                },
                {
                    "id": 5,
                    "type": "binary",
                    "text": "The Crafter communicates effectively with colleagues and stakeholders."
                },
                {
                    "id": 6,
                    "type": "binary",
                    "text": "The Crafter collaborates well within the team."
                },
                {
                    "id": 7,
                    "type": "binary",
                    "text": "The onboarding process adequately prepared the Crafter for their role."
                },
                {
                    "id": 8,
                    "type": "binary",
                    "text": "The Crafter aligns with the organization's values and culture."
                },
                {
                    "id": 9,
                    "type": "binary",
                    "text": "Overall, I am satisfied with the Crafter's progress during the initial period."
                }
            ]
        },
        {
            "id": 2,
            "title": "Additional Questions for Junior Crafters",
            "questions": [
                {
                    "id": 10,
                    "type": "binary",
                    "text": "The Crafter actively seeks feedback and applies it to improve performance."
                },
                {
                    "id": 11,
                    "type": "binary",
                    "text": "The Crafter demonstrates eagerness to learn new skills and processes."
                },
                {
                    "id": 12,
                    "type": "binary",
                    "text": "The Crafter asks relevant questions when clarification is needed."
                },
                {
                    "id": 13,
                    "type": "binary",
                    "text": "The Crafter shows the ability to work independently on basic tasks."
                },
                {
                    "id": 14,
                    "type": "binary",
                    "text": "The Crafter effectively follows established processes and guidelines."
                },
                {
                    "id": 15,
                    "type": "binary",
                    "text": "The Crafter demonstrates growth in knowledge and capability since joining."
                },
                {
                    "id": 16,
                    "type": "binary",
                    "text": "The Crafter is open to coaching and mentoring."
                },
                {
                    "id": 17,
                    "type": "binary",
                    "text": "The Crafter takes ownership of assigned work and follows through on commitments."
                },
                {
                    "id": 18,
                    "type": "binary",
                    "text": "The Crafter demonstrates the required foundational technical/professional skills for the role."
                }
            ]
        },
        {
            "id": 3,
            "title": "Open-Ended Questions",
            "questions": [
                {
                    "id": 19,
                    "type": "text",
                    "text": "What are the Crafter's key strengths?"
                },
                {
                    "id": 20,
                    "type": "text",
                    "text": "What areas require further development?"
                },
                {
                    "id": 21,
                    "type": "text",
                    "text": "What support or training would help the Crafter succeed?"
                },
                {
                    "id": 22,
                    "type": "text",
                    "text": "Are there any concerns regarding the Crafter's performance or behavior?"
                },
                {
                    "id": 23,
                    "type": "text",
                    "text": "Additional comments or recommendations."
                }
            ]
        }
    ],
    "options": {
        "binary": [
            "agree",
            "disagree"
        ]
    }
}

HOD_SURVEY_STRUCTURE_SENIOR = {
    "title": "HOD Survey (Assistant Manager and Above)",
    "sections": [
        {
            "id": 1,
            "title": "Core Assessment",
            "questions": [
                {
                    "id": 1,
                    "type": "binary",
                    "text": "The Crafter has adapted well to the team and work environment."
                },
                {
                    "id": 2,
                    "type": "binary",
                    "text": "The Crafter demonstrates a positive attitude and willingness to learn."
                },
                {
                    "id": 3,
                    "type": "binary",
                    "text": "The Crafter understands their role and responsibilities."
                },
                {
                    "id": 4,
                    "type": "binary",
                    "text": "The Crafter completes assigned tasks effectively and on time."
                },
                {
                    "id": 5,
                    "type": "binary",
                    "text": "The Crafter communicates effectively with colleagues and stakeholders."
                },
                {
                    "id": 6,
                    "type": "binary",
                    "text": "The Crafter collaborates well within the team."
                },
                {
                    "id": 7,
                    "type": "binary",
                    "text": "The onboarding process adequately prepared the Crafter for their role."
                },
                {
                    "id": 8,
                    "type": "binary",
                    "text": "The Crafter aligns with the organization's values and culture."
                },
                {
                    "id": 9,
                    "type": "binary",
                    "text": "Overall, I am satisfied with the Crafter's progress during the initial period."
                }
            ]
        },
        {
            "id": 2,
            "title": "Additional Questions for Senior Crafters",
            "questions": [
                {
                    "id": 10,
                    "type": "binary",
                    "text": "The Crafter demonstrates strong leadership and accountability."
                },
                {
                    "id": 11,
                    "type": "binary",
                    "text": "The Crafter effectively mentors and supports team members."
                },
                {
                    "id": 12,
                    "type": "binary",
                    "text": "The Crafter takes initiative in identifying and solving problems."
                },
                {
                    "id": 13,
                    "type": "binary",
                    "text": "The Crafter contributes to strategic discussions and decision-making."
                },
                {
                    "id": 14,
                    "type": "binary",
                    "text": "The Crafter effectively manages stakeholder expectations."
                },
                {
                    "id": 15,
                    "type": "binary",
                    "text": "The Crafter drives collaboration across teams and functions."
                },
                {
                    "id": 16,
                    "type": "binary",
                    "text": "The Crafter demonstrates expertise in their technical/professional domain."
                },
                {
                    "id": 17,
                    "type": "binary",
                    "text": "The Crafter identifies opportunities for process improvement and innovation."
                },
                {
                    "id": 18,
                    "type": "binary",
                    "text": "The Crafter makes sound decisions with minimal supervision."
                },
                {
                    "id": 19,
                    "type": "binary",
                    "text": "The Crafter positively influences team performance and culture."
                },
                {
                    "id": 20,
                    "type": "binary",
                    "text": "The Crafter effectively balances operational responsibilities with long-term objectives."
                }
            ]
        },
        {
            "id": 3,
            "title": "Open-Ended Questions",
            "questions": [
                {
                    "id": 21,
                    "type": "text",
                    "text": "What are the Crafter's key strengths?"
                },
                {
                    "id": 22,
                    "type": "text",
                    "text": "What areas require further development?"
                },
                {
                    "id": 23,
                    "type": "text",
                    "text": "What support or training would help the Crafter succeed?"
                },
                {
                    "id": 24,
                    "type": "text",
                    "text": "Are there any concerns regarding the Crafter's performance or behavior?"
                },
                {
                    "id": 25,
                    "type": "text",
                    "text": "Additional comments or recommendations."
                }
            ]
        }
    ],
    "options": {
        "binary": [
            "agree",
            "disagree"
        ]
    }
}

def _get_survey_structure(application, survey_type):
    from onboarding.models import SurveyStructure
    lookup_type = survey_type
    if survey_type == 'hod':
        is_senior = False
        if hasattr(application.job, 'mrf') and application.job.mrf and application.job.mrf.designation:
            designation_name = application.job.mrf.designation.name.lower()
            higher_keywords = [
                'assistant manager', 'associate manager', 'manager', 
                'senior manager', 'associate vice president', 
                'director', 'vp', 'vice president', 'president', 
                'head', 'chief', 'lead', 'principal', 'avp'
            ]
            for kw in higher_keywords:
                if kw in designation_name:
                    is_senior = True
                    break
        lookup_type = 'hod_senior' if is_senior else 'hod_junior'

    custom_structure = SurveyStructure.objects.filter(survey_type=lookup_type).first()
    if custom_structure and custom_structure.structure:
        return custom_structure.structure

    # Fallback to hardcoded constants and auto-create in DB for future
    default_structure = None
    if lookup_type == '30_day_candidate':
        default_structure = CANDIDATE_SURVEY_STRUCTURE
    elif lookup_type == 'hod_senior':
        default_structure = HOD_SURVEY_STRUCTURE_SENIOR
    elif lookup_type == 'hod_junior':
        default_structure = HOD_SURVEY_STRUCTURE_JUNIOR
    else:
        default_structure = SURVEY_90_DAY_STRUCTURE

    if default_structure:
        SurveyStructure.objects.update_or_create(
            survey_type=lookup_type,
            defaults={'structure': default_structure}
        )
        
    return default_structure

class GetSurveyStructureAPI(APIView):
    """Returns the full survey form structure for the frontend to render."""
    permission_classes = [permissions.AllowAny]

    def get(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        survey_type = request.query_params.get('survey_type', '30_day_candidate')

        # Check if already submitted
        from onboarding.models import SurveyResponse
        existing = SurveyResponse.objects.filter(
            job_application=application,
            survey_type=survey_type
        ).first()

        structure = _get_survey_structure(application, survey_type)

        return Response({
            "survey_type": survey_type,
            "candidate_name": application.candidate_name,
            "role": application.job.mrf.designation.name if hasattr(application.job, 'mrf') and application.job.mrf else "",
            "department": application.job.mrf.department.name if hasattr(application.job, 'mrf') and application.job.mrf else "",
            "date_of_joining": application.joining_date,
            "already_submitted": existing is not None and bool(existing.responses),
            "submitted_at": existing.submitted_at if (existing and bool(existing.responses)) else None,
            "structure": structure,
        })

class SurveyStructureManagerAPI(APIView):
    """API to view or update the customizable survey structures."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from onboarding.models import SurveyStructure
        
        # Ensure default structures exist
        defaults = {
            '30_day_candidate': CANDIDATE_SURVEY_STRUCTURE,
            'hod_senior': HOD_SURVEY_STRUCTURE_SENIOR,
            'hod_junior': HOD_SURVEY_STRUCTURE_JUNIOR,
            '90_day_candidate': SURVEY_90_DAY_STRUCTURE
        }
        
        for s_type, s_data in defaults.items():
            if not SurveyStructure.objects.filter(survey_type=s_type).exists():
                SurveyStructure.objects.create(survey_type=s_type, structure=s_data)
                
        structures = SurveyStructure.objects.all()
        return Response({
            s.survey_type: s.structure for s in structures
        })

    def patch(self, request):
        from onboarding.models import SurveyStructure
        survey_type = request.data.get('survey_type')
        structure_data = request.data.get('structure')
        
        if not survey_type or not structure_data:
            return Response({"error": "survey_type and structure are required."}, status=status.HTTP_400_BAD_REQUEST)
            
        obj, created = SurveyStructure.objects.update_or_create(
            survey_type=survey_type,
            defaults={'structure': structure_data}
        )
        return Response({"message": f"Structure for {survey_type} updated successfully."}, status=status.HTTP_200_OK)

class BulkSurveyDataAPI(APIView):
    """API to get survey data for all candidates in a specific time range."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from onboarding.models import SurveyResponse
        from django.utils.dateparse import parse_date
        
        start_date_str = request.query_params.get('start_date')
        end_date_str = request.query_params.get('end_date')
        survey_type = request.query_params.get('survey_type')
        
        queryset = SurveyResponse.objects.select_related('job_application').all()
        
        if start_date_str:
            start_date = parse_date(start_date_str)
            if start_date:
                queryset = queryset.filter(submitted_at__date__gte=start_date)
                
        if end_date_str:
            end_date = parse_date(end_date_str)
            if end_date:
                queryset = queryset.filter(submitted_at__date__lte=end_date)
                
        if survey_type:
            queryset = queryset.filter(survey_type=survey_type)
            
        data = []
        all_response_keys = set()
        
        for response in queryset:
            structure = _get_survey_structure(response.job_application, response.survey_type)
            qid_to_text = {}
            for section in structure.get("sections", []):
                for q in section.get("questions", []):
                    qid_to_text[str(q.get("id"))] = q.get("text", f"Question {q.get('id')}")

            resp_data = {
                "id": str(response.id),
                "Candidate Name": response.job_application.candidate_name,
                "Candidate Email": response.job_application.candidate_email,
                "Survey Type": response.survey_type,
                "Respondent Name": response.respondent_name,
                "Respondent Email": response.respondent_email,
                "Submitted At": response.submitted_at.strftime('%Y-%m-%d %H:%M:%S') if response.submitted_at else "",
            }
            if response.responses:
                for k, v in response.responses.items():
                    q_text = qid_to_text.get(k, f"Question {k}")
                    all_response_keys.add(q_text)
                    resp_data[q_text] = v
            data.append(resp_data)
            
        import openpyxl
        from django.http import HttpResponse

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Survey Data"

        # Define standard headers
        headers = [
            "id", "Candidate Name", "Candidate Email", "Survey Type",
            "Respondent Name", "Respondent Email", "Submitted At"
        ]
        
        # Sort the response keys alphabetically since they are now question texts
        dynamic_headers = sorted(list(all_response_keys))
        headers.extend(dynamic_headers)

        # Write headers
        for col_num, header_title in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col_num, value=header_title)
            cell.font = openpyxl.styles.Font(bold=True)

        # Write data
        for row_num, row_data in enumerate(data, 2):
            for col_num, header in enumerate(headers, 1):
                ws.cell(row=row_num, column=col_num, value=str(row_data.get(header, '')))

        response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = 'attachment; filename="survey_data.xlsx"'
        wb.save(response)
        
        return response

class CompleteSurveyAPI(APIView):
    permission_classes = [permissions.AllowAny]
    def patch(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        survey_type = request.data.get('survey_type', '30_day_candidate')

        responses_data = request.data.get('responses', {})

        # ── Respondent: auto-fill from DB for candidate surveys; require for HOD ──
        if survey_type in ('30_day_candidate', '90_day_candidate'):
            respondent_name = application.candidate_name or ''
            respondent_email = getattr(application, 'work_email', None) or application.candidate_email or ''
        else:
            # HOD survey — must be supplied in the request body
            respondent_name = request.data.get('respondent_name', '').strip()
            respondent_email = request.data.get('respondent_email', '').strip()
            if not respondent_name or not respondent_email:
                return Response(
                    {"error": "respondent_name and respondent_email are required for HOD surveys."},
                    status=status.HTTP_400_BAD_REQUEST
                )

        if not isinstance(responses_data, dict):
            return Response({"error": "'responses' must be a JSON object."}, status=status.HTTP_400_BAD_REQUEST)


        errors = {}
        structure = _get_survey_structure(application, survey_type)
        sections = structure.get("sections", [])
        
        for section in sections:
            for q in section.get("questions", []):
                qid = str(q.get("id"))
                qtype = q.get("type")
                # Default non-text questions to required, text to optional unless specified
                is_required = q.get("required", qtype != "text")
                
                val = responses_data.get(qid)
                
                # Normalize string values to handle casing and spacing (e.g., "Strongly Agree" -> "strongly_agree")
                if isinstance(val, str):
                    if qtype != "text":
                        val = val.lower().strip().replace(" ", "_")
                    else:
                        val = val.strip()
                    responses_data[qid] = val  # Update the data to save the clean version
                
                if val is None or (isinstance(val, str) and val == ""):
                    if is_required:
                        errors[qid] = f"Q{qid} is required."
                    continue
                
                if qtype == "binary" and val not in BINARY_OPTIONS:
                    errors[qid] = f"Q{qid}: must be one of {BINARY_OPTIONS}."
                elif qtype == "likert" and val not in LIKERT_OPTIONS:
                    errors[qid] = f"Q{qid}: must be one of {LIKERT_OPTIONS}."
                elif qtype == "recommend" and val not in RECOMMEND_OPTIONS:
                    errors[qid] = f"Q{qid}: must be one of {RECOMMEND_OPTIONS}."
                elif qtype == "text" and not isinstance(val, str):
                    errors[qid] = f"Q{qid}: must be a text string."

        if errors:
            return Response({"error": "Validation failed.", "fields": errors}, status=status.HTTP_400_BAD_REQUEST)

        # ── Uniqueness guard: block re-submissions ────────────────────────────
        from onboarding.models import SurveyResponse
        existing = SurveyResponse.objects.filter(
            job_application=application,
            survey_type=survey_type
        ).first()

        if existing and existing.responses:
            return Response(
                {
                    "error": "Survey already submitted.",
                    "already_submitted": True,
                    "submitted_at": existing.submitted_at,
                },
                status=status.HTTP_409_CONFLICT
            )

        # ── Persist ─────────────────────────────────────────────────────────
        survey_response, _ = SurveyResponse.objects.update_or_create(
            job_application=application,
            survey_type=survey_type,
            defaults={
                'respondent_name': respondent_name,
                'respondent_email': respondent_email,
                'responses': responses_data,
            }
        )

        # ── Update completion flag based on survey type ───────────────────────
        if survey_type == 'hod':
            application.is_hod_survey_filled = True
            application.save(update_fields=['is_hod_survey_filled'])
        elif survey_type == '90_day_candidate':
            application.is_d90_survey_filled = True
            application.save(update_fields=['is_d90_survey_filled'])
        else:
            # Default: 30-day candidate survey
            application.is_satisfaction_survey_filled = True
            application.save(update_fields=['is_satisfaction_survey_filled'])

        # ── Generate PDF & Send Email to Responsible Person ───────────────────
        try:
            from onboarding.utils.pdf_maker import generate_survey_pdf
            from onboarding.utils.sender import send_email
            
            structure = _get_survey_structure(application, survey_type)
            pdf_filename, pdf_bytes, pdf_mime = generate_survey_pdf(survey_response, structure)
            
            hr_email = "talent@knowcraft.in"
            subject = f"Survey Completed: {survey_response.get_survey_type_display()} - {application.candidate_name}"
            body = f"The {survey_response.get_survey_type_display()} has been filled out for {application.candidate_name}.\n\nPlease find the detailed responses attached."
            
            send_email(
                to=hr_email,
                subject=subject,
                text=body,
                attachments=[(pdf_filename, pdf_bytes, pdf_mime)],
                event="survey_filled",
                email_type="internal",
                candidate=application
            )
        except Exception as e:
            logger.error(f"Failed to send survey completion email for {application.candidate_name}: {e}")

        return Response({"message": "Survey submitted successfully."}, status=status.HTTP_200_OK)

class DownloadSurveyAPI(APIView):
    """API to download a specific survey response as PDF."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        survey_type = request.query_params.get('survey_type', '30_day_candidate')
        
        from onboarding.models import SurveyResponse
        survey_response = get_object_or_404(
            SurveyResponse, 
            job_application=application, 
            survey_type=survey_type
        )
        
        try:
            from onboarding.utils.pdf_maker import generate_survey_pdf
            from django.http import HttpResponse
            
            structure = _get_survey_structure(application, survey_type)
            pdf_filename, pdf_bytes, pdf_mime = generate_survey_pdf(survey_response, structure)
            
            response = HttpResponse(pdf_bytes, content_type=pdf_mime)
            response['Content-Disposition'] = f'attachment; filename="{pdf_filename}"'
            return response
        except Exception as e:
            logger.error(f"Failed to generate PDF for {application.candidate_name}: {e}")
            return Response({"error": "Failed to generate PDF"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


def _save_onboarding_call_notes(request, application, call_type):
    from onboarding.models import OnboardingCall

    notes_provided = "mom_notes" in request.data
    transcript = request.FILES.get("transcript_file")
    call = OnboardingCall.objects.filter(
        job_application=application,
        call_type=call_type,
    ).first()

    if call is None and not notes_provided and transcript is None:
        return None
    if call is None:
        call = OnboardingCall.objects.create(
            job_application=application,
            call_type=call_type,
        )

    update_fields = []
    if notes_provided:
        notes = request.data.get("mom_notes")
        if notes is None:
            notes = ""
        if not isinstance(notes, str):
            raise ValueError("mom_notes must be a text value.")
        call.mom_notes = notes
        update_fields.append("mom_notes")

    old_transcript = call.transcript_file if transcript else None
    if transcript:
        call.transcript_file = transcript
        update_fields.append("transcript_file")

    if update_fields:
        call.save(update_fields=update_fields)
        if old_transcript:
            old_transcript.delete(save=False)
    return call


def _parse_call_datetime_ist(raw_value):
    """
    Parse an onboarding call datetime string consistently in Asia/Kolkata (IST).
    - Naive strings (e.g. '2026-12-21T14:30') are treated as IST regardless of OS TZ.
    - Offset/Z strings (e.g. '2026-12-21T09:00:00Z' or '+05:30') are converted to IST.
    Does not reject past datetimes so notes/transcripts can still be updated on past calls.
    """
    from zoneinfo import ZoneInfo
    from dateutil.parser import parse

    ist = ZoneInfo("Asia/Kolkata")
    dt = parse(str(raw_value).strip())
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=ist)
    return dt.astimezone(ist)


def _format_call_datetime_ist(dt):
    """Serialize a stored call datetime as ISO-8601 in IST (+05:30)."""
    from zoneinfo import ZoneInfo

    if not dt:
        return None
    ist = ZoneInfo("Asia/Kolkata")
    if dt.tzinfo is None or dt.utcoffset() is None:
        dt = dt.replace(tzinfo=ist)
    return dt.astimezone(ist).isoformat()


def _serialize_onboarding_call(request, call, can_view_documents):
    if not call:
        return None
    return {
        "id": str(call.id),
        "call_type": call.call_type,
        "organizer_email": call.organizer_email,
        "attendee_emails": call.attendee_emails or [],
        "start_time": _format_call_datetime_ist(call.start_time),
        "end_time": _format_call_datetime_ist(call.end_time),
        "meeting_id": call.meeting_id,
        "meeting_link": call.meeting_link,
        "mom_notes": call.mom_notes if can_view_documents else None,
        "transcript_file_url": (
            request.build_absolute_uri(call.transcript_file.url)
            if call.transcript_file and can_view_documents else None
        ),
        "created_at": call.created_at,
    }


def _can_manage_onboarding_call_documents(request, application):
    user = request.user
    return (
        user.is_authenticated
        and user.role in {"admin", "hr_manager", "hr"}
        and user.company_id == getattr(application.job, "company_id", None)
    )


class ScheduleD45CallAPI(APIView):
    permission_classes = [permissions.AllowAny]
    def patch(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        if (
            ("mom_notes" in request.data or "transcript_file" in request.FILES)
            and not _can_manage_onboarding_call_documents(request, application)
        ):
            return Response(
                {"detail": "Only HR users in the candidate's company can update call notes or transcripts."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if (
            "mom_notes" in request.data
            and request.data.get("mom_notes") is not None
            and not isinstance(request.data.get("mom_notes"), str)
        ):
            return Response(
                {"error": "mom_notes must be a text value."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
        organizer_email = (request.data.get('organizer_email') or '').strip()
        if not organizer_email and request.user and request.user.is_authenticated:
            organizer_email = (getattr(request.user, 'email', None) or '').strip()

        start_time_str = request.data.get('start_time')
        end_time_str = request.data.get('end_time')
        # Extra attendees beyond the candidate (e.g. HR, HOD)
        attendee_emails = request.data.get('attendee_emails', [])
        if isinstance(attendee_emails, str):
            attendee_emails = [attendee_emails]
            
        from django.conf import settings
        if not organizer_email and getattr(settings, 'ONBOARDING_DEBUG_MINUTES', False):
            organizer_email = "harshil@jmstech.co"
        if getattr(settings, 'ONBOARDING_DEBUG_MINUTES', False) and not attendee_emails:
            attendee_emails = ["zeelsh@jmstech.co", "anand@jmstech.co"]
        
        if organizer_email and start_time_str and end_time_str:
            try:
                from booking.utils import create_teams_meeting, update_teams_meeting
                from onboarding.models import OnboardingCall

                start_dt = _parse_call_datetime_ist(start_time_str)
                end_dt = _parse_call_datetime_ist(end_time_str)
                candidate_email = application.work_email or application.candidate_email
                subject = f"Day 45 Check-in Call: {application.candidate_name}"

                # Build deduplicated attendee list: candidate first, then extras
                all_attendees = [candidate_email] + [
                    e for e in attendee_emails if e and e != candidate_email
                ]

                # Check if a meeting already exists for this candidate
                existing_call = OnboardingCall.objects.filter(
                    job_application=application, call_type="d45"
                ).first()

                # Detect whether this is a genuine reschedule or just a notes/transcript update
                def _dt_matches(stored, incoming):
                    if not stored:
                        return False
                    # Compare ignoring microseconds to handle serialisation rounding
                    return abs((stored - incoming).total_seconds()) < 60

                is_reschedule = not (
                    existing_call
                    and _dt_matches(existing_call.start_time, start_dt)
                    and _dt_matches(existing_call.end_time, end_dt)
                )

                if is_reschedule:
                    if existing_call and existing_call.meeting_id:
                        # ── UPDATE the existing Teams calendar event ──
                        event = update_teams_meeting(
                            organizer_email=organizer_email,
                            event_id=existing_call.meeting_id,
                            start_dt=start_dt,
                            end_dt=end_dt,
                            subject=subject,
                        )
                        meeting_id = existing_call.meeting_id
                        meeting_link = existing_call.meeting_link
                    else:
                        # ── CREATE a fresh Teams meeting ──
                        event = create_teams_meeting(
                            organizer_email, all_attendees, start_dt, end_dt, subject
                        )
                        meeting_id = event.get("id") if event else None
                        meeting_link = (
                            (event.get("onlineMeeting") or {}).get("joinUrl")
                            or event.get("onlineMeetingUrl")
                            or (event.get("onlineMeeting") or {}).get("joinWebUrl")
                            or None
                        ) if event else None

                    # Persist / update the DB record with new schedule
                    OnboardingCall.objects.update_or_create(
                        job_application=application,
                        call_type="d45",
                        defaults={
                            "organizer_email": organizer_email,
                            "attendee_emails": all_attendees,
                            "start_time": start_dt,
                            "end_time": end_dt,
                            "meeting_id": meeting_id,
                            "meeting_link": meeting_link,
                        }
                    )

                    # Send candidate reminder only on an actual reschedule
                    from onboarding.utils.notifications import notify_candidate
                    notify_candidate(application, "d45_call_candidate_reminder")

            except Exception as e:
                import logging
                logger = logging.getLogger(__name__)
                logger.error(f"Error creating/updating Teams meeting for D45: {e}")
                return Response({"error": f"Failed to book MS Teams meeting: {str(e)}"}, status=status.HTTP_400_BAD_REQUEST)
                
        try:
            call = _save_onboarding_call_notes(request, application, "d45")
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if call and call.start_time:
            application.is_d45_call_scheduled = True
            application.save(update_fields=['is_d45_call_scheduled'])
        message = (
            "Day 45 check-in call booked and marked as scheduled."
            if call and call.start_time else "Day 45 call details updated successfully."
        )
        return Response({
            "message": message,
            "call": _serialize_onboarding_call(
                request,
                call,
                _can_manage_onboarding_call_documents(request, application),
            ),
        }, status=status.HTTP_200_OK)

class ScheduleD90CallAPI(APIView):
    permission_classes = [permissions.AllowAny]
    def patch(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        if (
            ("mom_notes" in request.data or "transcript_file" in request.FILES)
            and not _can_manage_onboarding_call_documents(request, application)
        ):
            return Response(
                {"detail": "Only HR users in the candidate's company can update call notes or transcripts."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if (
            "mom_notes" in request.data
            and request.data.get("mom_notes") is not None
            and not isinstance(request.data.get("mom_notes"), str)
        ):
            return Response(
                {"error": "mom_notes must be a text value."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
        organizer_email = (request.data.get('organizer_email') or '').strip()
        if not organizer_email and request.user and request.user.is_authenticated:
            organizer_email = (getattr(request.user, 'email', None) or '').strip()

        start_time_str = request.data.get('start_time')
        end_time_str = request.data.get('end_time')
        # Extra attendees beyond the candidate (e.g. HR, HOD)
        attendee_emails = request.data.get('attendee_emails', [])
        if isinstance(attendee_emails, str):
            attendee_emails = [attendee_emails]
            
        from django.conf import settings
        if not organizer_email and getattr(settings, 'ONBOARDING_DEBUG_MINUTES', False):
            organizer_email = "harshil@jmstech.co"
        if getattr(settings, 'ONBOARDING_DEBUG_MINUTES', False) and not attendee_emails:
            attendee_emails = ["zeelsh@jmstech.co", "anand@jmstech.co"]
        
        if organizer_email and start_time_str and end_time_str:
            try:
                from booking.utils import create_teams_meeting, update_teams_meeting
                from onboarding.models import OnboardingCall

                start_dt = _parse_call_datetime_ist(start_time_str)
                end_dt = _parse_call_datetime_ist(end_time_str)
                candidate_email = application.work_email or application.candidate_email
                subject = f"Day 90 Final Review Call: {application.candidate_name}"

                # Build deduplicated attendee list: candidate first, then extras
                all_attendees = [candidate_email] + [
                    e for e in attendee_emails if e and e != candidate_email
                ]

                # Check if a meeting already exists for this candidate
                existing_call = OnboardingCall.objects.filter(
                    job_application=application, call_type="d90"
                ).first()

                # Detect whether this is a genuine reschedule or just a notes/transcript update
                def _dt_matches(stored, incoming):
                    if not stored:
                        return False
                    return abs((stored - incoming).total_seconds()) < 60

                is_reschedule = not (
                    existing_call
                    and _dt_matches(existing_call.start_time, start_dt)
                    and _dt_matches(existing_call.end_time, end_dt)
                )

                if is_reschedule:
                    if existing_call and existing_call.meeting_id:
                        # ── UPDATE the existing Teams calendar event ──
                        event = update_teams_meeting(
                            organizer_email=organizer_email,
                            event_id=existing_call.meeting_id,
                            start_dt=start_dt,
                            end_dt=end_dt,
                            subject=subject,
                        )
                        meeting_id = existing_call.meeting_id
                        meeting_link = existing_call.meeting_link
                    else:
                        # ── CREATE a fresh Teams meeting ──
                        event = create_teams_meeting(
                            organizer_email, all_attendees, start_dt, end_dt, subject
                        )
                        meeting_id = event.get("id") if event else None
                        meeting_link = (
                            (event.get("onlineMeeting") or {}).get("joinUrl")
                            or event.get("onlineMeetingUrl")
                            or (event.get("onlineMeeting") or {}).get("joinWebUrl")
                            or None
                        ) if event else None

                    # Persist / update the DB record with new schedule
                    OnboardingCall.objects.update_or_create(
                        job_application=application,
                        call_type="d90",
                        defaults={
                            "organizer_email": organizer_email,
                            "attendee_emails": all_attendees,
                            "start_time": start_dt,
                            "end_time": end_dt,
                            "meeting_id": meeting_id,
                            "meeting_link": meeting_link,
                        }
                    )

                    # Send candidate reminder only on an actual reschedule
                    from onboarding.utils.notifications import notify_candidate
                    notify_candidate(application, "d90_call_candidate_reminder")

            except Exception as e:
                import logging
                logger = logging.getLogger(__name__)
                logger.error(f"Error creating/updating Teams meeting for D90: {e}")
                return Response({"error": f"Failed to book MS Teams meeting: {str(e)}"}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            call = _save_onboarding_call_notes(request, application, "d90")
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if call and call.start_time:
            application.is_d90_call_scheduled = True
            application.save(update_fields=['is_d90_call_scheduled'])
        message = (
            "Day 90 final review call booked and marked as scheduled."
            if call and call.start_time else "Day 90 call details updated successfully."
        )
        return Response({
            "message": message,
            "call": _serialize_onboarding_call(
                request,
                call,
                _can_manage_onboarding_call_documents(request, application),
            ),
        }, status=status.HTTP_200_OK)

class OnboardingJourneyAPI(APIView):
    """
    GET /api/onboarding/application/<id>/journey/

    Returns a consolidated snapshot of the candidate's end-to-end onboarding
    journey — from initialization through to Day 90 — including:
      • Candidate & role details
      • MRF / Requisition details
      • Key milestone dates and completion flags
      • D45 / D90 call schedule data
      • All survey responses enriched with question text
      • Onboarding task lists and their tasks
      • IT ticket and buddy info
    """
    permission_classes = [permissions.AllowAny]

    @staticmethod
    def _build_question_map(structure):
        """Flatten survey structure sections into {str(qid): (section_title, question_text)}."""
        qmap = {}
        for section in structure.get("sections", []):
            section_title = section.get("title", "")
            for q in section.get("questions", []):
                qmap[str(q["id"])] = (section_title, q["text"])
        return qmap

    @staticmethod
    def _enrich_responses(raw_responses, question_map):
        """Convert {str(id): answer} to [{question_id, section, question, answer}] in survey order."""
        enriched = []
        for qid, (section_title, question_text) in question_map.items():
            enriched.append({
                "question_id": int(qid),
                "section": section_title,
                "question": question_text,
                "answer": raw_responses.get(qid),
            })
        return enriched

    def get(self, request, id):
        from onboarding.models import OnboardingCall, SurveyResponse, OnboardingTaskList, DocumentEsignTask, OnboardingForm
        from django.utils import timezone as tz

        application = get_object_or_404(JobApplication, id=id)

        # ── Days since joining ─────────────────────────────────────────────
        joining_date = application.joining_date
        if joining_date:
            from onboarding.utils.onboarding_tasks import get_days_until_joining

            days_since_joining = -get_days_until_joining(
                application,
                now=tz.now(),
            )
        else:
            days_since_joining = None

        # ── MRF / Requisition details ──────────────────────────────────────
        mrf_data = None
        is_senior = False
        try:
            if application.job and application.job.mrf:
                mrf = application.job.mrf
                designation_name = mrf.designation.name if mrf.designation else ""
                higher_keywords = [
                    'assistant manager', 'associate manager', 'manager',
                    'senior manager', 'associate vice president',
                    'director', 'vp', 'vice president', 'president',
                    'head', 'chief', 'lead', 'principal', 'avp'
                ]
                is_senior = any(kw in designation_name.lower() for kw in higher_keywords)
                mrf_data = {
                    "id": str(mrf.id),
                    "requisition_no": mrf.requisition_no,
                    "mrf_name": mrf.mrf_name,
                    "designation": designation_name,
                    "department": mrf.department.name if mrf.department else "",
                    "position_department": mrf.position_department.name if mrf.position_department else "",
                    "team": mrf.team,
                    "location": mrf.location,
                    "job_type": mrf.job_type,
                    "no_of_vacancies": mrf.no_of_vacancies,
                    "experience_range": mrf.experience_range,
                    "salary_range": mrf.salary_range,
                    "status": mrf.status,
                    "priority": mrf.priority,
                    "requested_by_name": mrf.requested_by_name,
                    "requested_by_designation": mrf.requested_by_designation,
                    "date_of_request": mrf.date_of_request,
                    "expected_date_of_joining": mrf.expected_date_of_joining,
                }
        except Exception:
            pass

        # ── Onboarding calls ───────────────────────────────────────────────
        def serialize_call(call):
            if not call:
                return None
            return {
                "id": str(call.id),
                "call_type": call.call_type,
                "organizer_email": call.organizer_email,
                "attendee_emails": call.attendee_emails or [],
                "start_time": _format_call_datetime_ist(call.start_time),
                "end_time": _format_call_datetime_ist(call.end_time),
                "meeting_id": call.meeting_id,
                "meeting_link": call.meeting_link,
                "mom_notes": call.mom_notes if can_view_call_documents else None,
                "transcript_file_url": (
                    request.build_absolute_uri(call.transcript_file.url)
                    if call.transcript_file and can_view_call_documents else None
                ),
                "created_at": call.created_at,
            }

        d45_call = OnboardingCall.objects.filter(
            job_application=application, call_type="d45"
        ).first()
        d90_call = OnboardingCall.objects.filter(
            job_application=application, call_type="d90"
        ).first()
        can_view_call_documents = _can_manage_onboarding_call_documents(
            request, application
        )

        # ── Survey enrichment ──────────────────────────────────────────────
        hod_structure = HOD_SURVEY_STRUCTURE_SENIOR if is_senior else HOD_SURVEY_STRUCTURE_JUNIOR
        structure_map = {
            "30_day_candidate": CANDIDATE_SURVEY_STRUCTURE,
            "hod":              hod_structure,
            "90_day_candidate": SURVEY_90_DAY_STRUCTURE,
        }

        def serialize_survey(survey, survey_type):
            if not survey:
                return None
            raw = survey.responses or {}
            structure = structure_map.get(survey_type, {})
            qmap = self._build_question_map(structure)
            enriched = self._enrich_responses(raw, qmap) if raw else []
            return {
                "id": str(survey.id),
                "survey_type": survey_type,
                "survey_title": structure.get("title", ""),
                "respondent_name": survey.respondent_name,
                "respondent_email": survey.respondent_email,
                "is_submitted": bool(raw),
                "submitted_at": survey.submitted_at,
                "responses": enriched,
            }

        surveys_qs = SurveyResponse.objects.filter(job_application=application)
        survey_map = {s.survey_type: s for s in surveys_qs}

        # ── Task lists & tasks ─────────────────────────────────────────────
        task_lists = OnboardingTaskList.objects.filter(
            job_application=application
        ).prefetch_related("tasks")

        task_data = []
        for tl in task_lists:
            tasks = []
            for t in tl.tasks.all():
                tasks.append({
                    "id": str(t.id),
                    "title": t.title,
                    "description": t.description,
                    "status": t.status,
                    "assigned_to": t.assigned_to.get_full_name() if t.assigned_to else None,
                    "due_date": t.due_date,
                    "created_at": t.created_at,
                    "updated_at": t.updated_at,
                })
            task_data.append({
                "id": str(tl.id),
                "name": tl.name,
                "description": tl.description,
                "created_at": tl.created_at,
                "tasks": tasks,
            })

        # ── Resolve actual email addresses for milestone traceability ─────
        candidate_email_display = application.work_email or application.candidate_email or "—"
        candidate_personal_email = application.candidate_email or "—"
        buddy_emails = ", ".join(filter(None, [
            application.technical_buddy_email,
            application.cultural_buddy_email,
        ])) or "Not assigned"

        onboarding_form_exists = OnboardingForm.objects.filter(job_application=application).exists()
        is_onboarding_initiated = bool(application.it_ticket_ref) or onboarding_form_exists

        hod_name = (getattr(application, 'hod_name', None) or '').strip()
        hod_email = (getattr(application, 'hod_email', None) or '').strip()
        hod_assigned = bool(hod_name or hod_email)
        if hod_name and hod_email:
            hod_detail = f"{hod_name} ({hod_email})"
        else:
            hod_detail = hod_name or hod_email or "Pending assignment"

        reporting_manager_name = (getattr(application, 'reporting_manager_name', None) or '').strip()
        reporting_manager_email = (getattr(application, 'reporting_manager_email', None) or '').strip()
        reporting_manager_assigned = bool(reporting_manager_name or reporting_manager_email)
        if reporting_manager_name and reporting_manager_email:
            reporting_manager_detail = f"{reporting_manager_name} ({reporting_manager_email})"
        else:
            reporting_manager_detail = reporting_manager_name or reporting_manager_email or "Pending assignment"

        milestones = [
            {
                "key": "onboarding_initiated",
                "label": "Event 0 — Offer Accepted & IT Ticket Raised",
                "completed": is_onboarding_initiated,
                "detail": f"IT Ticket: {application.it_ticket_ref}" if application.it_ticket_ref else ("Form Submitted" if onboarding_form_exists else None),
                "emails_sent": "IT Team (internal), HR (CC)",
            },
            {
                "key": "doj_minus_15",
                "label": "Day -15 — IT Provisioning Update",
                "completed": bool(application.is_doj_minus_15_triggered),
                "detail": "VPN/Asset task updated",
                "emails_sent": "IT Team (internal)",
            },
            {
                "key": "doj_minus_7",
                "label": "Day -7 — HOD / Admin Notification",
                "completed": bool(application.is_doj_minus_7_triggered),
                "detail": "HOD notified, Admin tasks created",
                "emails_sent": "HOD (internal), Admin Team (internal)",
            },
            {
                "key": "doj_minus_2",
                "label": "Day -2 — Welcome Email",
                "completed": bool(application.is_doj_minus_2_triggered),
                "detail": None,
                "emails_sent": candidate_personal_email,
            },
            {
                "key": "joined",
                "label": "Day 0 — Joined & Account Activation",
                "completed": application.status == "joined" or bool(application.is_doj_0_triggered),
                "detail": "Buddy Assigned, Account Activated",
                "emails_sent": f"{candidate_email_display}" + (f", Buddies: {buddy_emails}" if buddy_emails != "Not assigned" else ""),
            },
            {
                "key": "hod_assigned",
                "label": "Day 0 — HOD Assigned",
                "completed": hod_assigned,
                "detail": hod_detail,
                "emails_sent": hod_email or "None",
            },
            {
                "key": "reporting_manager_assigned",
                "label": "Day 0 — Reporting Manager Assigned",
                "completed": reporting_manager_assigned,
                "detail": reporting_manager_detail,
                "emails_sent": reporting_manager_email or "None",
            },
            {
                "key": "joining_day_manager_email",
                "label": "Day 0 — Team & Reporting Manager Details Sent",
                "completed": bool(application.is_joining_day_manager_email_sent),
                "detail": (
                    "Sent to candidate (CC: HOD, Team Mgr, RM)"
                    if application.is_joining_day_manager_email_sent
                    else "Pending (sent on Day 0 once managers assigned)"
                ),
                "emails_sent": (
                    f"Candidate: {candidate_email_display}"
                    + (f", CC: {reporting_manager_email}" if reporting_manager_email else "")
                ) if application.is_joining_day_manager_email_sent else "None",
            },
            {
                "key": "doj_0_esign",
                "label": "Day 0 / +1 — E-Sign Documents Sent",
                "completed": DocumentEsignTask.objects.filter(job_application=application).exclude(status='pending').exists(),
                "detail": "Statutory Forms dispatched to Zoho Sign",
                "emails_sent": candidate_email_display,
            },
            {
                "key": "doj_0_esign_signed",
                "label": "Day 0 / +1 — E-Sign Documents Signed",
                # True if at least one doc is uploaded/sent AND ALL uploaded docs are signed
                "completed": (
                    DocumentEsignTask.objects.filter(job_application=application).exclude(status='pending').exists()
                    and not DocumentEsignTask.objects.filter(job_application=application).exclude(status__in=['pending', 'signed', 'completed']).exists()
                ),
                "detail": "All statutory documents signed",
                "emails_sent": "None (signed by candidate via Zoho Sign)",
            },
            {
                "key": "doj_plus_7",
                "label": "Day +7 — BGV Status Check",
                "completed": bool(application.is_doj_7_triggered),
                "detail": "Escalated" if application.is_escalated else "Clear",
                "emails_sent": "HR Team (internal — only if BGV unclear)",
            },
            {
                "key": "d30_survey_sent",
                "label": "Day +30 — Satisfaction Surveys Sent",
                "completed": application.is_d30_survey_sent,
                "detail": None,
                "emails_sent": f"Candidate: {candidate_email_display}, HOD (internal)",
            },
            {
                "key": "d30_survey_filled",
                "label": "Day +30 — Candidate Survey Filled",
                "completed": application.is_satisfaction_survey_filled,
                "detail": None,
                "emails_sent": "None (submitted by candidate)",
            },
            {
                "key": "hod_survey_filled",
                "label": "Day +30 — HOD Survey Filled",
                # True only when the HOD actually submits responses — not just when the email was sent
                "completed": bool(survey_map.get("hod") and survey_map["hod"].responses),
                "detail": None,
                "emails_sent": "None (submitted by HOD)",
            },
            {
                "key": "d45_call_scheduled",
                "label": "Day +45 — Check-in Call Scheduled",
                # True only when HR actually books the call (OnboardingCall record with a start_time)
                "completed": bool(d45_call and d45_call.start_time),
                "detail": _format_call_datetime_ist(d45_call.start_time) if d45_call and d45_call.start_time else None,
                "emails_sent": f"Candidate: {candidate_email_display}, HR (internal calendar invite)",
            },
            {
                "key": "d90_survey_sent",
                "label": "Day +90 — Final Survey Sent",
                "completed": application.is_d90_survey_sent,
                "detail": None,
                "emails_sent": candidate_email_display,
            },
            {
                "key": "d90_survey_filled",
                "label": "Day +90 — Survey Filled",
                "completed": application.is_d90_survey_filled,
                "detail": None,
                "emails_sent": "None (submitted by candidate)",
            },
            {
                "key": "d90_call_scheduled",
                "label": "Day +90 — Final Review Scheduled",
                # True only when HR actually books the call (OnboardingCall record with a start_time)
                "completed": bool(d90_call and d90_call.start_time),
                "detail": _format_call_datetime_ist(d90_call.start_time) if d90_call and d90_call.start_time else None,
                "emails_sent": f"Candidate: {candidate_email_display}, HR (internal calendar invite)",
            },
            {
                "key": "it_ticket_closed",
                "label": "Day +90 — Onboarding Process Completed",
                "completed": application.it_ticket_closed,
                "detail": None,
                "emails_sent": "None (ME ticket closed automatically)",
            },
        ]

        data = {
            # ── Candidate ────────────────────────────────────────────
            "candidate": {
                "id": str(application.id),
                "name": application.candidate_name,
                "email": application.candidate_email,
                "work_email": application.work_email,
                "work_email_exists": bool(application.work_email),
                "phone": application.candidate_phone,
                "status": application.status,
                "joining_date": joining_date,
                "days_since_joining": days_since_joining,
                "is_escalated": application.is_escalated,
                "it_ticket_ref": application.it_ticket_ref,
                "it_ticket_raised": is_onboarding_initiated,
                "onboarding_initiation_form_filled": onboarding_form_exists,
                "it_ticket_closed": application.it_ticket_closed,
                "emp_account_active": application.emp_account_active,
                "is_undertaking_signoff_completed": getattr(application, 'is_undertaking_signoff_completed', False),
                "hod_name": getattr(application, 'hod_name', None),
                "hod_email": getattr(application, 'hod_email', None),
                "reporting_manager_name": getattr(application, 'reporting_manager_name', None),
                "reporting_manager_email": getattr(application, 'reporting_manager_email', None),
                "team_manager_name": getattr(application, 'team_manager_name', None),
                "team_manager_email": getattr(application, 'team_manager_email', None),
            },

            # ── MRF / Requisition ────────────────────────────────────
            "mrf": mrf_data,

            # ── Buddies ──────────────────────────────────────────────
            "buddies": {
                "technical_buddy_name": application.technical_buddy_name,
                "technical_buddy_email": application.technical_buddy_email,
                "cultural_buddy_name": application.cultural_buddy_name,
                "cultural_buddy_email": application.cultural_buddy_email,
            },

        # ── E-Sign Docs ──────────────────────────────────────────
            "esign_docs": [
                {
                    "id": str(doc.id),
                    "doc_type": doc.doc_type,
                    "doc_type_display": doc.get_doc_type_display(),
                    "status": doc.status,
                    "status_display": doc.get_status_display(),
                    "source_file_url": (
                        request.build_absolute_uri(doc.source_file.url)
                        if doc.source_file else None
                    ),
                    "signed_file_url": (
                        request.build_absolute_uri(doc.signed_file.url)
                        if doc.signed_file else None
                    ),
                    "zoho_request_id": doc.zoho_request_id,
                    "zoho_document_id": doc.zoho_document_id,
                    "generated_at": doc.generated_at,
                    "sent_at": doc.sent_at,
                    "viewed_at": doc.viewed_at,
                    "signed_at": doc.signed_at,
                    "completed_at": doc.completed_at,
                }
                for doc in DocumentEsignTask.objects.filter(job_application=application).order_by('created_at')
            ],


            # ── Milestones ───────────────────────────────────────────
            "milestones": milestones,

            # ── Calls ────────────────────────────────────────────────
            "calls": {
                "d45": serialize_call(d45_call),
                "d90": serialize_call(d90_call),
            },

            # ── Surveys (enriched Q&A) ───────────────────────────────
            "surveys": {
                "30_day_candidate": serialize_survey(
                    survey_map.get("30_day_candidate"), "30_day_candidate"
                ),
                "hod": serialize_survey(
                    survey_map.get("hod"), "hod"
                ),
                "90_day_candidate": serialize_survey(
                    survey_map.get("90_day_candidate"), "90_day_candidate"
                ),
            },

            # ── Tasks ────────────────────────────────────────────────
            "task_lists": task_data,
        }

        return Response(data, status=status.HTTP_200_OK)


class GetManageEngineSitesAPI(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        from .utils.zoho_manageengine import ManageEngineClient
        client = ManageEngineClient()
        sites = client.get_sites()
        return Response({"sites": sites}, status=status.HTTP_200_OK)

class GetManageEngineAssetsAPI(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        from .utils.zoho_manageengine import ManageEngineClient
        client = ManageEngineClient()
        assets = client.get_assets()
        return Response({"assets": assets}, status=status.HTTP_200_OK)

class GetManageEngineDepartmentsAPI(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        from .utils.zoho_manageengine import ManageEngineClient
        client = ManageEngineClient()
        departments = client.get_departments()
        return Response({"departments": departments}, status=status.HTTP_200_OK)

class GetManageEngineDesignationsAPI(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        from .utils.zoho_manageengine import ManageEngineClient
        client = ManageEngineClient()
        designations = client.get_designations()
        return Response({"designations": designations}, status=status.HTTP_200_OK)

class ManageEngineRequestersAPI(APIView):
    permission_classes = [permissions.IsAuthenticated]
    
    def get(self, request):
        from .utils.zoho_manageengine import ManageEngineClient
        client = ManageEngineClient()
        requesters = client.get_requesters()
        return Response({"requesters": requesters}, status=status.HTTP_200_OK)

    def post(self, request):
        from .utils.zoho_manageengine import ManageEngineClient
        
        first_name = request.data.get("first_name")
        email_id = request.data.get("email")
        
        if not first_name or not email_id:
            return Response(
                {"error": "requester object with first_name and email_id is required"}, 
                status=status.HTTP_400_BAD_REQUEST
            )
            
        client = ManageEngineClient()
        requester = client.create_requester(first_name=first_name, email_id=email_id)
        
        if requester:
            return Response({"requester": requester}, status=status.HTTP_201_CREATED)
        else:
            return Response(
                {"error": "Failed to create requester in ManageEngine"}, 
                status=status.HTTP_400_BAD_REQUEST
            )

class OnboardingTaskListViewSet(ModelViewSet):
    queryset = OnboardingTaskList.objects.all()
    serializer_class = OnboardingTaskListSerializer
    permission_classes = [permissions.AllowAny]

    def get_queryset(self):
        queryset = super().get_queryset()
        job_application_id = self.request.query_params.get('job_application_id')
        
        if job_application_id:
            queryset = queryset.filter(job_application_id=job_application_id)
            
        return queryset

class OnboardingTaskViewSet(ModelViewSet):
    queryset = OnboardingTask.objects.all()
    serializer_class = OnboardingTaskSerializer
    permission_classes = [permissions.AllowAny]

    def get_queryset(self):
        queryset = super().get_queryset()
        task_list_id = self.request.query_params.get('task_list_id')
        assigned_to_id = self.request.query_params.get('assigned_to_id')
        
        if task_list_id:
            queryset = queryset.filter(task_list_id=task_list_id)
        if assigned_to_id:
            queryset = queryset.filter(assigned_to_id=assigned_to_id)
            
        return queryset

class DocumentEsignTaskViewSet(ModelViewSet):
    """
    CRUD viewset for DocumentEsignTask.

    Important rules:
    - Create (POST) and file upload via update (PATCH/PUT) are only permitted
      when the linked job_application has a work_email set.
    - Filtering: ?job_application_id=<uuid>  and/or  ?status=<status>
    """
    queryset = DocumentEsignTask.objects.all()
    serializer_class = DocumentEsignTaskSerializer
    permission_classes = [permissions.AllowAny]

    # ── helpers ───────────────────────────────────────────────────────────
    def _get_application_from_request(self):
        """Return the JobApplication referenced in the request body or instance."""
        app_id = self.request.data.get("job_application")
        if not app_id:
            return None
        try:
            return JobApplication.objects.get(id=app_id)
        except (JobApplication.DoesNotExist, Exception):
            return None

    # ── queryset ──────────────────────────────────────────────────────────
    def get_queryset(self):
        queryset = super().get_queryset()
        job_application_id = self.request.query_params.get('job_application_id')
        status_filter = self.request.query_params.get('status')

        if job_application_id:
            queryset = queryset.filter(job_application_id=job_application_id)
        if status_filter:
            queryset = queryset.filter(status=status_filter)

        return queryset

    # ── create ────────────────────────────────────────────────────────────
    def create(self, request, *args, **kwargs):
        """
        Block creation when the linked job_application has no work_email.
        """
        application = self._get_application_from_request()
        if application is None:
            return Response(
                {"error": "A valid job_application ID is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not application.work_email:
            return Response(
                {
                    "error": "E-sign document upload is only available after the candidate's "
                             "work email has been set. Please set the work_email on the "
                             "job application first.",
                    "work_email_missing": True,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().create(request, *args, **kwargs)

    # ── update (PUT / PATCH) ──────────────────────────────────────────────
    def update(self, request, *args, **kwargs):
        """
        Block updates (including source_file uploads) when work_email is absent.
        """
        instance = self.get_object()
        application = instance.job_application
        if not application.work_email:
            return Response(
                {
                    "error": "E-sign document upload is only available after the candidate's "
                             "work email has been set. Please set the work_email on the "
                             "job application first.",
                    "work_email_missing": True,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().update(request, *args, **kwargs)

    # ── retrieve ──────────────────────────────────────────────────────────
    def retrieve(self, request, *args, **kwargs):
        response = super().retrieve(request, *args, **kwargs)
        instance = self.get_object()
        response.data["work_email"] = instance.job_application.work_email
        response.data["work_email_exists"] = bool(instance.job_application.work_email)
        return response

    # ── list ─────────────────────────────────────────────────────────────
    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        results = response.data.get("results") if isinstance(response.data, dict) else response.data
        if isinstance(results, list):
            for item in results:
                try:
                    app = JobApplication.objects.only("work_email").get(id=item["job_application"])
                    item["work_email"] = app.work_email
                    item["work_email_exists"] = bool(app.work_email)
                except Exception:
                    item["work_email"] = None
                    item["work_email_exists"] = False
        return response

    # ── bulk upload ───────────────────────────────────────────────────────
    @action(detail=False, methods=["post"], url_path="bulk-upload")
    def bulk_upload(self, request, *args, **kwargs):
        """
        Upload multiple e-sign source files in a single multipart POST.

        Required field:
          - job_application  (UUID of the JobApplication)

        For each document, pass a file field named:
          doc_type__<DOC_TYPE>
          e.g.  doc_type__SA, doc_type__NDA, doc_type__BOND, doc_type__KRA

        Valid DOC_TYPE codes (see DocumentEsignTask.DOC_TYPE_CHOICES):
          SA, NDA, BOND, ISMS_1, ISMS_2, FORM_2, NOMINATION_INS, KRA,
          FORM_F, FORM_11, IT_ASSET

        Response body:
          {
            "job_application": "<uuid>",
            "candidate_name":  "...",
            "total": 3,
            "results": [
              {"doc_type": "SA",  "status": "created", "record_status": "ready", "id": "..."},
              {"doc_type": "NDA", "status": "updated", "record_status": "ready", "id": "..."},
              {"doc_type": "XYZ", "error": "..."},
            ]
          }

        HTTP 200 when all files succeeded; HTTP 207 when at least one failed.
        """
        from django.utils import timezone as tz

        app_id = request.data.get("job_application")
        if not app_id:
            return Response(
                {"error": "job_application is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            application = JobApplication.objects.get(id=app_id)
        except (JobApplication.DoesNotExist, Exception):
            return Response(
                {"error": f"No JobApplication found with id '{app_id}'."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not application.work_email:
            return Response(
                {
                    "error": (
                        "E-sign document upload is only available after the candidate's "
                        "work email has been set. Please set the work_email on the "
                        "job application first."
                    ),
                    "work_email_missing": True,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Collect valid doc type codes from the model choices
        valid_doc_types = {code for code, _ in DocumentEsignTask.DOC_TYPE_CHOICES}

        # Gather all uploaded files whose field name starts with "doc_type__"
        PREFIX = "doc_type__"
        uploaded_files = {
            key[len(PREFIX):].upper(): file_obj
            for key, file_obj in request.FILES.items()
            if key.startswith(PREFIX)
        }

        if not uploaded_files:
            return Response(
                {
                    "error": (
                        "No files provided. Send each file with a field name prefixed "
                        "by 'doc_type__', e.g. 'doc_type__SA', 'doc_type__NDA'."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        results = []
        for doc_type, file_obj in uploaded_files.items():
            # Validate doc_type code
            if doc_type not in valid_doc_types:
                results.append({
                    "doc_type": doc_type,
                    "error": (
                        f"'{doc_type}' is not a valid doc_type. "
                        f"Valid choices: {sorted(valid_doc_types)}"
                    ),
                })
                continue

            try:
                from onboarding.utils.zoho_sign import mark_manual_esign_upload_meta

                instance, created = DocumentEsignTask.objects.get_or_create(
                    job_application=application,
                    doc_type=doc_type,
                )
                instance.reset_signature_state()
                instance.source_file = file_obj
                instance.generated_at = tz.now()
                instance.source_meta = mark_manual_esign_upload_meta(instance.source_meta)
                instance.save(update_fields=[
                    "source_file", "signed_file", "status", "zoho_request_id",
                    "zoho_document_id", "raw_response", "sent_at", "viewed_at",
                    "signed_at", "completed_at", "reminder_sent_at",
                    "decline_reason", "generated_at", "source_meta",
                ])

                results.append({
                    "doc_type": doc_type,
                    "doc_type_display": instance.get_doc_type_display(),
                    "status": "created" if created else "updated",
                    "record_status": instance.status,
                    "id": str(instance.id),
                    "source_file_url": request.build_absolute_uri(instance.source_file.url),
                    "signed_file_url": (
                        request.build_absolute_uri(instance.signed_file.url)
                        if instance.signed_file else None
                    ),
                })
            except Exception as exc:
                results.append({
                    "doc_type": doc_type,
                    "error": str(exc),
                })

        all_ok = all("error" not in r for r in results)
        
        if all_ok:
            from onboarding.utils.zoho_sign import send_document_to_zoho_sign
            from onboarding.utils.notifications import notify_candidate
            
            # Send each newly uploaded document to Zoho Sign immediately
            for result in results:
                if result.get("status") in ["created", "updated"] and "id" in result:
                    try:
                        doc = DocumentEsignTask.objects.get(id=result["id"])
                        
                        # Ensure file pointer is at the start
                        if doc.source_file:
                            try:
                                doc.source_file.file.seek(0)
                            except Exception:
                                pass

                        zoho_res = send_document_to_zoho_sign(doc)
                        if zoho_res:
                            doc.refresh_from_db()
                            result["record_status"] = doc.status
                            
                            notify_candidate(
                                application, "esign_request",
                                cc=[],
                                extra_context={"doc_type": doc.get_doc_type_display()},
                            )
                        else:
                            result["error"] = "Failed to dispatch to Zoho Sign. Check logs or zoho credentials."
                    except Exception as e:
                        result["error"] = f"Dispatch error: {str(e)}"

        http_status = status.HTTP_200_OK if all_ok else status.HTTP_207_MULTI_STATUS
        return Response(
            {
                "job_application": str(application.id),
                "candidate_name": application.candidate_name,
                "total": len(results),
                "results": results,
            },
            status=http_status,
        )

    # ── send single doc to Zoho Sign ──────────────────────────────────────
    @action(detail=True, methods=["post"], url_path="send-to-zoho")
    def send_to_zoho(self, request, *args, **kwargs):
        """
        POST /api/esign-docs/<id>/send-to-zoho/

        Sends a single DocumentEsignTask to Zoho Sign:
          - If a manual source_file was uploaded, uses send_document_to_zoho_sign.
          - If it is a statutory document (SA, NDA, BOND, ISMS_1, ISMS_2, HANDBOOK)
            without a manual upload (or auto-generated), generates & dispatches it
            directly to Zoho Sign with placed signature/date fields.
        """
        from onboarding.utils.zoho_sign import (
            STATUTORY_DIRECT_DOC_TYPES,
            ZohoSignDispatchError,
            is_manual_esign_upload,
            send_document_to_zoho_sign,
            send_statutory_document_to_zoho,
        )

        instance = self.get_object()

        if instance.status not in ("ready", "pending"):
            return Response(
                {
                    "error": f"Document is already in '{instance.status}' state. "
                             "Only 'ready' documents can be sent to Zoho Sign."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        is_manual = is_manual_esign_upload(instance)
        if is_manual:
            if instance.status != "ready":
                return Response(
                    {
                        "error": f"Document is already in '{instance.status}' state. "
                                 "Only 'ready' documents can be sent to Zoho Sign."
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            result = send_document_to_zoho_sign(instance)
            if result:
                return Response(
                    {
                        "message": "Document successfully sent to Zoho Sign.",
                        "doc_type": instance.doc_type,
                        "doc_type_display": instance.get_doc_type_display(),
                        "zoho_request_id": instance.zoho_request_id,
                        "zoho_document_id": instance.zoho_document_id,
                        "status": instance.status,
                    },
                    status=status.HTTP_200_OK,
                )
            return Response(
                {"error": "Failed to send document to Zoho Sign. Check server logs for details."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        is_statutory = instance.doc_type in STATUTORY_DIRECT_DOC_TYPES
        is_auto_generated = bool((instance.source_meta or {}).get("auto_generated"))
        auto_generate_requested = str(request.data.get("auto_generate", "")).strip().lower() in ("1", "true", "yes")

        if not instance.source_file and not (is_statutory and (auto_generate_requested or is_auto_generated)):
            if instance.status != "ready":
                return Response(
                    {
                        "error": f"Document is already in '{instance.status}' state. "
                                 "Only 'ready' documents can be sent to Zoho Sign."
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response(
                {"error": "No source_file uploaded for this document yet."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if is_statutory and (not instance.source_file or is_auto_generated):
            try:
                res = send_statutory_document_to_zoho(
                    candidate=instance.job_application,
                    doc_type=instance.doc_type,
                    document_task=instance,
                    is_quicksend=True,
                    zoho_only=True,
                    extra_data=request.data.get("extra_data") or None,
                    branch_address=request.data.get("branch_address"),
                    reconfirmed_joining_date=request.data.get("joining_date"),
                    role_overrides=request.data.get("role_overrides"),
                )
            except ZohoSignDispatchError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            except Exception:
                return Response(
                    {"error": "Failed to send document to Zoho Sign. Check server logs for details."},
                    status=status.HTTP_502_BAD_GATEWAY,
                )

            return Response(
                {
                    "message": "Document successfully sent to Zoho Sign.",
                    "doc_type": instance.doc_type,
                    "doc_type_display": instance.get_doc_type_display(),
                    "zoho_request_id": instance.zoho_request_id,
                    "zoho_document_id": instance.zoho_document_id,
                    "status": instance.status,
                    "mode": res.get("mode"),
                },
                status=status.HTTP_200_OK,
            )

        result = send_document_to_zoho_sign(instance)

        if result:
            return Response(
                {
                    "message": "Document successfully sent to Zoho Sign.",
                    "doc_type": instance.doc_type,
                    "doc_type_display": instance.get_doc_type_display(),
                    "zoho_request_id": instance.zoho_request_id,
                    "zoho_document_id": instance.zoho_document_id,
                    "status": instance.status,
                },
                status=status.HTTP_200_OK,
            )

        return Response(
            {"error": "Failed to send document to Zoho Sign. Check server logs for details."},
            status=status.HTTP_502_BAD_GATEWAY,
        )

    # ── send all ready docs (and pending statutory docs) to Zoho Sign ─────
    @action(detail=False, methods=["post"], url_path="send-all-to-zoho")
    def send_all_to_zoho(self, request, *args, **kwargs):
        """
        POST /api/esign-docs/send-all-to-zoho/
        Body: { "job_application": "<uuid>" }

        Sends every manually uploaded DocumentEsignTask in 'ready' state via
        send_document_to_zoho_sign, plus any pending/ready statutory documents
        directly via send_statutory_document_to_zoho.
        """
        from django.db.models import Q
        from onboarding.utils.zoho_sign import (
            STATUTORY_DIRECT_DOC_TYPES,
            is_manual_esign_upload,
            send_document_to_zoho_sign,
            send_statutory_document_to_zoho,
        )

        app_id = request.data.get("job_application")
        if not app_id:
            return Response(
                {"error": "job_application is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            application = JobApplication.objects.get(id=app_id)
        except (JobApplication.DoesNotExist, Exception):
            return Response(
                {"error": f"No JobApplication found with id '{app_id}'."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not application.work_email:
            return Response(
                {
                    "error": "Cannot send e-sign documents — candidate has no work_email set.",
                    "work_email_missing": True,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        include_auto_statutory = str(
            request.data.get("include_auto_statutory")
            if request.data.get("include_auto_statutory") is not None
            else request.data.get("auto_generate", "")
        ).strip().lower() in ("1", "true", "yes")

        query_filter = Q(status="ready") & ~Q(source_file="")
        if include_auto_statutory:
            query_filter = query_filter | Q(
                doc_type__in=STATUTORY_DIRECT_DOC_TYPES,
                status__in=["pending", "ready"],
            )

        target_docs = DocumentEsignTask.objects.filter(
            job_application=application
        ).filter(query_filter)

        if not target_docs.exists():
            return Response(
                {
                    "message": "No documents in 'ready' state found for this candidate. "
                               "Upload files via bulk-upload first.",
                    "job_application": str(application.id),
                    "total": 0,
                    "results": [],
                },
                status=status.HTTP_200_OK,
            )

        results = []
        for doc in target_docs:
            try:
                is_auto_statutory = (
                    doc.doc_type in STATUTORY_DIRECT_DOC_TYPES
                    and not is_manual_esign_upload(doc)
                    and (
                        include_auto_statutory
                        or bool((doc.source_meta or {}).get("auto_generated"))
                    )
                )
                if is_auto_statutory:
                    res = send_statutory_document_to_zoho(
                        candidate=application,
                        doc_type=doc.doc_type,
                        document_task=doc,
                        is_quicksend=True,
                        zoho_only=True,
                    )
                    results.append({
                        "doc_type": doc.doc_type,
                        "doc_type_display": doc.get_doc_type_display(),
                        "status": doc.status,
                        "zoho_request_id": doc.zoho_request_id,
                        "zoho_document_id": doc.zoho_document_id,
                        "mode": res.get("mode"),
                        "id": str(doc.id),
                    })
                else:
                    result = send_document_to_zoho_sign(doc)
                    if result:
                        results.append({
                            "doc_type": doc.doc_type,
                            "doc_type_display": doc.get_doc_type_display(),
                            "status": doc.status,
                            "zoho_request_id": doc.zoho_request_id,
                            "zoho_document_id": doc.zoho_document_id,
                            "id": str(doc.id),
                        })
                    else:
                        results.append({
                            "doc_type": doc.doc_type,
                            "doc_type_display": doc.get_doc_type_display(),
                            "error": "Zoho Sign returned no data — check server logs.",
                            "id": str(doc.id),
                        })
            except Exception as exc:
                results.append({
                    "doc_type": doc.doc_type,
                    "doc_type_display": doc.get_doc_type_display(),
                    "error": str(exc),
                    "id": str(doc.id),
                })

        all_ok = all("error" not in r for r in results)
        http_status = status.HTTP_200_OK if all_ok else status.HTTP_207_MULTI_STATUS
        return Response(
            {
                "job_application": str(application.id),
                "candidate_name": application.candidate_name,
                "total": len(results),
                "results": results,
            },
            status=http_status,
        )

    @action(detail=False, methods=["post"], url_path="send-statutory")
    def send_statutory(self, request, *args, **kwargs):
        """
        POST /api/esign-docs/send-statutory/
        Body: { "job_application": "<uuid>", "doc_types": [...], ... }

        Generates and sends all (or selected) Statutory Documents directly to Zoho
        Sign without requiring manual HR PDF uploads.
        """
        app_id = request.data.get("job_application")
        if not app_id:
            return Response(
                {"error": "job_application is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            application = JobApplication.objects.get(id=app_id)
        except (JobApplication.DoesNotExist, Exception):
            return Response(
                {"error": f"No JobApplication found with id '{app_id}'."},
                status=status.HTTP_404_NOT_FOUND,
            )

        return _handle_send_statutory_esign_request(application, request.data)

class VerifyD5DocumentAPI(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        if application.is_d5_verification_completed:
            return Response({'message': 'Verification already completed.'}, status=status.HTTP_400_BAD_REQUEST)
        
        application.is_d5_verification_completed = True
        application.save(update_fields=['is_d5_verification_completed', 'updated_at'])
        
        return Response({'message': 'Verification completed successfully.'}, status=status.HTTP_200_OK)


class CalculateAnnexureFromCTCApi(APIView):
    """
    Department-, designation-, and CTC-aware calculator endpoint for the Annexure Form.
    Auto-resolves Grade (A-E from Structure.xlsx when omitted), Designation bonus %,
    and Department profile (US Taxation/US Accounts vs General) with no DB write.
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        from decimal import Decimal
        from .utils.pdf_maker import (
            calculate_salary_annexure_from_ctc,
            get_annexure_calculation_metadata,
            get_default_annexure_notes,
            validate_pf_mode_for_ctc,
        )

        offered_ctc = request.data.get("offered_ctc") or request.data.get("ctc_annual")
        if not offered_ctc:
            return Response(
                {"error": "offered_ctc (or ctc_annual) is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            ctc_val = int(Decimal(str(offered_ctc)))
        except Exception:
            return Response(
                {"error": "offered_ctc must be a valid number"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        raw_grade = request.data.get("grade")
        designation = request.data.get("designation")
        department = request.data.get("department")
        pf_mode = request.data.get("pf_mode")
        include_pf = request.data.get("include_pf", True)
        include_pt = request.data.get("include_pt", True)
        bonus_rate = request.data.get("bonus_rate")
        custom_bonus_rate = request.data.get("custom_bonus_rate")
        bonus_rate_percent = request.data.get("bonus_rate_percent")

        try:
            validate_pf_mode_for_ctc(ctc_val, pf_mode=pf_mode, include_pf=bool(include_pf))
            meta = get_annexure_calculation_metadata(
                ctc_val,
                grade=raw_grade or "auto",
                designation=designation,
                department=department,
                pf_mode=pf_mode,
                include_pf=bool(include_pf),
                bonus_rate=bonus_rate,
                custom_bonus_rate=custom_bonus_rate,
                bonus_rate_percent=bonus_rate_percent,
            )
            breakdown = calculate_salary_annexure_from_ctc(
                ctc_val,
                grade=meta["grade"],
                designation=designation,
                department=department,
                pf_mode=meta["pf_mode"],
                include_pf=bool(include_pf),
                include_pt=bool(include_pt),
                bonus_rate=bonus_rate,
                custom_bonus_rate=custom_bonus_rate,
                bonus_rate_percent=bonus_rate_percent,
            )
        except ValueError as exc:
            return Response(
                {"error": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Add a few human-readable labels for the frontend form
        readable = {
            "ctc_annual": f"₹{breakdown['ctc_annual']:,}",
            "ctc_monthly": f"₹{breakdown['ctc_monthly']:,}",
            "gross_monthly": f"₹{breakdown['gross_monthly']:,}",
            "net_monthly": f"₹{breakdown['net_monthly']:,}",
            "basic_da": f"₹{breakdown['basic_da']:,}",
            "hra": f"₹{breakdown.get('hra', 0):,}",
            "special_allowance": f"₹{breakdown.get('special_allowance', 0):,}",
            "employer_pf": f"₹{breakdown.get('employer_pf', 0):,}",
            "employee_pf": f"₹{breakdown.get('employee_pf', 0):,}",
        }

        return Response(
            {
                "success": True,
                "offered_ctc": ctc_val,
                "grade": meta["grade"],
                "designation": designation,
                "department": meta["department"],
                "variant": meta["variant"],
                "probation_period": meta["probation_period"],
                "bonus_rate": meta["bonus_rate"],
                "bonus_rate_percent": meta["bonus_rate_percent"],
                "applied_bonus_rate": meta["applied_bonus_rate"],
                "applied_bonus_percent": meta["applied_bonus_percent"],
                "is_custom_bonus_rate": meta["is_custom_bonus_rate"],
                "bonus_rate_options": meta["bonus_rate_options"],
                "pf_mode": meta["pf_mode"],
                "breakdown": breakdown,
                "readable": readable,
                "default_notes": get_default_annexure_notes(),
                "message": "Annexure calculated from CTC, designation, and department using Structure_18.12.2026.xlsx & department rules",
            },
            status=status.HTTP_200_OK,
        )


# ======================================================================
# [NEW WORKFLOW] Candidate Annexure Portal & Versioned Offer Letter Drafts
# ======================================================================


class CandidateAnnexurePortalAPI(APIView):
    """
    GET /api/onboarding/candidate-annexure/<token>/
    Tokenized public view allowing a candidate to inspect their Salary Annexure
    and customizable notes on a separate portal page before approving or rejecting.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, token):
        from .utils.pdf_maker import compute_offer_compensation, resolve_annexure_notes

        annexure = get_object_or_404(
            SalaryAnnexure.objects.select_related(
                "job_application",
                "job_application__job",
                "job_application__job__department",
                "job_application__job__designation",
            ),
            candidate_portal_token=token,
        )
        candidate = annexure.job_application
        comp = compute_offer_compensation(annexure)
        notes_data = resolve_annexure_notes(annexure, variant="salary_annexure")
        department = getattr(annexure, "department", None) or ""
        if not department:
            try:
                department = candidate.job.department.name or ""
            except Exception:
                department = ""

        from django.urls import reverse

        return Response(
            {
                "annexure_id": str(annexure.id),
                "candidate_id": str(candidate.id),
                "candidate_name": candidate.candidate_name,
                "candidate_email": candidate.candidate_email,
                "designation": annexure.designation,
                "department": department,
                "grade": getattr(annexure, "grade", None),
                "effective_from": str(annexure.effective_from),
                "status": annexure.status,
                "version": (getattr(annexure, "revision_count", 0) or 0) + 1,
                "can_respond": annexure.status == "sent",
                "rejection_reason": annexure.rejection_reason or "",
                "sent_at": annexure.candidate_portal_sent_at,
                "responded_at": annexure.candidate_responded_at,
                "ctc_annual": int(round(comp["ctc_a"])),
                "ctc_monthly": int(round(comp["ctc_m"])),
                "gross_monthly": int(round(comp["gross_m"])),
                "net_monthly": int(round(comp["net_m"])),
                "breakup": {k: int(round(v)) if isinstance(v, (int, float)) else v for k, v in comp.items()},
                "notes": annexure.notes or "",
                "custom_annexure_notes": annexure.custom_annexure_notes,
                "effective_notes": notes_data,
                "pdf_url": request.build_absolute_uri(
                    reverse("candidate-annexure-portal-pdf", kwargs={"token": token})
                ),
            },
            status=status.HTTP_200_OK,
        )


class CandidateAnnexurePortalPDFAPI(APIView):
    """
    GET /api/onboarding/candidate-annexure/<token>/pdf/
    Inline PDF stream of the candidate's Salary Annexure on the review portal.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, token):
        from django.http import HttpResponse
        from .utils.pdf_maker import generate_salary_annexure_pdf

        annexure = get_object_or_404(SalaryAnnexure, candidate_portal_token=token)
        filename, pdf_bytes, mime = generate_salary_annexure_pdf(annexure)
        response = HttpResponse(pdf_bytes, content_type=mime)
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response


class CandidateAnnexureDecisionAPI(APIView):
    """
    POST /api/onboarding/candidate-annexure/<token>/decision/
    Candidate Approves or Rejects (mandatory reason) the Salary Annexure from the portal.
    Notifies HR immediately; if Approved, lets HR keep approved annexure or create Offer Letter.
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request, token):
        annexure = get_object_or_404(SalaryAnnexure, candidate_portal_token=token)
        if annexure.status != "sent":
            return Response(
                {"error": f"Annexure is currently '{annexure.status}' and cannot be decided on."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Candidate may only decide after HR has reviewed (reviewed_by set; status still "sent")
        if not getattr(annexure, "reviewed_by", None):
            return Response(
                {"error": "Annexure is awaiting HR review before candidate approval is allowed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        decision = str(request.data.get("decision") or request.data.get("action") or "").strip().lower()
        if decision in ("approved", "approve", "accept"):
            normalized_decision = "approve"
        elif decision in ("rejected", "reject", "decline"):
            normalized_decision = "reject"
        else:
            return Response(
                {"error": "decision must be 'approve' or 'reject'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason = str(request.data.get("reason") or request.data.get("rejection_reason") or "").strip()
        if normalized_decision == "reject" and not reason:
            return Response(
                {"error": "Rejection reason is mandatory when rejecting the Salary Annexure."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        app = annexure.job_application
        now_ts = timezone.now()
        annexure.candidate_responded_at = now_ts
        annexure.updated_at = now_ts

        if normalized_decision == "reject":
            annexure.status = "rejected"
            annexure.rejection_reason = reason
            annexure.save(update_fields=["status", "rejection_reason", "candidate_responded_at", "updated_at"])
            automation_engine(app, app.status, "rejected_annexure")
            log_salary_annexure_history(
                annexure,
                action="rejected",
                user=None,
                remarks=f"Candidate rejected via portal: {reason}",
            )
            send_hr_annexure_decision_email(annexure, "reject", reason=reason)
            return Response(
                {
                    "message": "Salary annexure rejected and HR notified for revision.",
                    "status": annexure.status,
                    "rejection_reason": annexure.rejection_reason,
                },
                status=status.HTTP_200_OK,
            )

        # Candidate approve → ONLY now change status. No auto Zoho / offer send.
        annexure.status = "approved"
        annexure.rejection_reason = ""
        annexure.save(update_fields=["status", "rejection_reason", "candidate_responded_at", "updated_at"])
        automation_engine(app, app.status, "approved_annexure")
        log_salary_annexure_history(
            annexure,
            action="approved",
            user=None,
            remarks="Candidate approved via portal (no auto offer dispatch)",
        )
        send_hr_annexure_decision_email(annexure, "approve")
        return Response(
            {
                "message": "Salary annexure approved.",
                "status": annexure.status,
                "next_actions": ["create_offer_letter_v2", "send_offer_v2"],
            },
            status=status.HTTP_200_OK,
        )


class OfferLetterDraftAPI(APIView):
    """
    GET / POST /api/onboarding/application/<id>/offer-letter/draft/
    - GET: returns populated editable Offer Letter fields (all template fields) and existing versions.
    - POST: Direct Create Offer Letter / Generate Offer Letter Draft (supports Option 2 bypassing
            candidate annexure approval, Keep as Draft, or Send immediately via Zoho Sign).
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        latest_offer = (
            OfferDocument.objects.filter(application=application)
            .order_by("-is_latest", "-version", "-created_at")
            .first()
        )
        effective_fields = _build_merged_offer_fields(application, base_offer=latest_offer)
        versions = OfferDocument.objects.filter(application=application).order_by("-version", "-created_at")
        return Response(
            {
                "application_id": str(application.id),
                "candidate_name": application.candidate_name,
                "application_status": application.status,
                "latest_offer": OfferDocumentSerializer(latest_offer, context={"request": request}).data if latest_offer else None,
                "offer_fields": effective_fields,
                "versions": OfferDocumentSerializer(versions, many=True, context={"request": request}).data,
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, id):
        application = get_object_or_404(JobApplication, id=id)
        try:
            incoming_fields = _extract_offer_fields_payload(request.data)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        latest_offer = (
            OfferDocument.objects.filter(application=application)
            .order_by("-is_latest", "-version", "-created_at")
            .first()
        )
        offer_doc = _save_new_offer_version(
            application,
            incoming_fields=incoming_fields,
            user=request.user,
            base_offer=latest_offer,
            notes=request.data.get("notes"),
            action="created",
        )
        if application.status not in ("offer_pending", "offer_sent"):
            automation_engine(application, application.status, "offer_pending")

        send_now = _is_truthy(request.data.get("send_now")) or str(request.data.get("action") or "").strip().lower() == "send"
        if not send_now:
            return Response(
                {
                    "message": f"Offer letter v{offer_doc.version} saved as draft",
                    "offer_document": OfferDocumentSerializer(offer_doc, context={"request": request}).data,
                },
                status=status.HTTP_201_CREATED,
            )

        from .utils.zoho_sign import recall_zoho_offer, send_offer_letter_v2_zoho

        had_sent_before = False
        for old_offer in OfferDocument.objects.filter(application=application, zoho_document_id__isnull=False).exclude(pk=offer_doc.pk):
            if (old_offer.status or "").lower() in ("sent", "viewed"):
                had_sent_before = True
                try:
                    recall_zoho_offer(old_offer)
                    old_offer.status = "cancelled"
                    old_offer.save(update_fields=["status", "updated_at"])
                except Exception:
                    pass

        result = send_offer_letter_v2_zoho(
            application,
            offer_doc=offer_doc,
            reconfirmed_joining_date=(offer_doc.offer_fields or {}).get("joining_date"),
            branch_address=(offer_doc.offer_fields or {}).get("branch_address"),
            extra_data=offer_doc.offer_fields or None,
        )
        offer_doc.refresh_from_db()
        log_offer_letter_history(
            offer_doc,
            action="resent" if had_sent_before else "sent",
            user=request.user,
            remarks=f"Offer Letter v{offer_doc.version} dispatched to candidate",
        )
        return Response(
            {
                "message": f"Offer letter v{offer_doc.version} sent to candidate",
                "offer_document": OfferDocumentSerializer(offer_doc, context={"request": request}).data,
                "result": result,
            },
            status=status.HTTP_200_OK,
        )


class OfferDocumentViewSet(ModelViewSet):
    """
    CRUD + versioning + preview + Zoho Sign send/resend for Offer Letter drafts:
      - GET /api/onboarding/offer-letters/?candidate_id=<uuid>
      - PATCH /api/onboarding/offer-letters/{id}/ (edit all fields or save new version)
      - POST /api/onboarding/offer-letters/{id}/save-version/ (save new draft version)
      - GET /api/onboarding/offer-letters/{id}/preview/ (preview exact version PDF)
      - POST /api/onboarding/offer-letters/{id}/send/ (send or recall prior & resend latest)
    """
    queryset = OfferDocument.objects.select_related("application").prefetch_related("history")
    serializer_class = OfferDocumentSerializer

    def get_queryset(self):
        user = self.request.user
        qs = super().get_queryset()
        if getattr(user, "role", None) not in ("admin", "hr_manager"):
            qs = qs.filter(
                Q(application__job__is_private=False) |
                Q(application__job__is_private=True, application__job__posted_by=user) |
                Q(application__job__is_private=True, application__job__selected_viewers=user) |
                Q(application__job__is_private=True, application__job__assigned_to_consultancy=user) |
                Q(application__job__is_private=True, application__job__assigned_to_internal_hr=user) |
                Q(application__job__is_private=True, application__job__assigned_internal_hrs=user) |
                Q(application__job__is_private=True, application__job__assigned_consultancies=user)
            )
        candidate_id = self.request.query_params.get("candidate_id")
        if candidate_id:
            qs = qs.filter(application_id=candidate_id)
        return qs.order_by("-is_latest", "-version", "-created_at")

    def partial_update(self, request, *args, **kwargs):
        offer_doc = self.get_object()
        req_data = _request_payload(request) or getattr(request, "data", None) or {}
        try:
            incoming_fields = _extract_offer_fields_payload(req_data)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        create_new = _is_truthy(req_data.get("save_new_version")) or _is_truthy(req_data.get("create_new_version")) or offer_doc.status != "draft"
        if create_new:
            new_doc = _save_new_offer_version(
                offer_doc.application,
                incoming_fields=incoming_fields,
                user=request.user,
                base_offer=offer_doc,
                notes=req_data.get("notes"),
                action="new_version",
            )
            return Response(self.get_serializer(new_doc).data, status=status.HTTP_200_OK)

        merged_fields = _build_merged_offer_fields(offer_doc.application, base_offer=offer_doc, incoming=incoming_fields)
        offer_doc.offer_fields = merged_fields
        if "notes" in req_data:
            offer_doc.notes = req_data.get("notes")
        offer_doc.updated_by = request.user
        offer_doc.updated_at = timezone.now()
        try:
            from django.core.files.base import ContentFile
            from django.utils.text import slugify
            from .utils.pdf_maker import generate_offer_letter_pdf

            cand_slug = slugify(merged_fields.get("candidate_name") or offer_doc.application.candidate_name or "candidate") or "candidate"
            _, pdf_bytes, _ = generate_offer_letter_pdf(
                offer_doc.application,
                getattr(offer_doc.application, "salary_annexure", None),
                extra_data=merged_fields,
            )
            offer_doc.signed_file.save(f"{cand_slug}-offer-v{offer_doc.version}.pdf", ContentFile(pdf_bytes), save=False)
        except Exception as exc:
            logger.warning("Could not refresh Offer draft PDF on update: %s", exc)
        offer_doc.save()
        log_offer_letter_history(
            offer_doc,
            action="updated",
            user=request.user,
            remarks=f"Offer Letter draft v{offer_doc.version} updated",
        )
        return Response(self.get_serializer(offer_doc).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="save-version")
    def save_version(self, request, pk=None):
        """POST /api/offer-letters/{id}/save-version/ -> Save HR edits as a new draft version."""
        offer_doc = self.get_object()
        req_data = _request_payload(request) or getattr(request, "data", None) or {}
        try:
            incoming_fields = _extract_offer_fields_payload(req_data)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        new_doc = _save_new_offer_version(
            offer_doc.application,
            incoming_fields=incoming_fields,
            user=request.user,
            base_offer=offer_doc,
            notes=req_data.get("notes"),
            action="new_version",
        )
        return Response(
            {
                "message": f"Saved Offer Letter draft v{new_doc.version}",
                "offer_document": self.get_serializer(new_doc).data,
            },
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["get"], url_path="preview")
    def preview(self, request, pk=None):
        """GET /api/onboarding/offer-letters/{id}/preview/ -> Inline Offer Letter PDF for this version."""
        from django.http import HttpResponse
        from .utils.pdf_maker import generate_offer_letter_pdf

        offer_doc = self.get_object()
        query_extra = _extract_annexure_notes_extra_data(request.query_params)
        merged_fields = {**(offer_doc.offer_fields or {}), **query_extra}
        filename, pdf_bytes, mime = generate_offer_letter_pdf(
            offer_doc.application,
            getattr(offer_doc.application, "salary_annexure", None),
            extra_data=merged_fields or None,
        )
        response = HttpResponse(pdf_bytes, content_type=mime)
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response

    @action(detail=True, methods=["post"], url_path="send")
    def send_offer(self, request, pk=None):
        """
        POST /api/offer-letters/{id}/send/
        Send this Offer Letter version to candidate via Zoho Sign (recalling any prior sent Zoho offer).
        """
        from .utils.zoho_sign import recall_zoho_offer, send_offer_letter_v2_zoho

        offer_doc = self.get_object()
        app = offer_doc.application
        req_data = _request_payload(request) or getattr(request, "data", None) or {}
        try:
            incoming_fields = _extract_offer_fields_payload(req_data)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if incoming_fields:
            offer_doc.offer_fields = _build_merged_offer_fields(app, base_offer=offer_doc, incoming=incoming_fields)
            offer_doc.updated_by = request.user
            offer_doc.updated_at = timezone.now()
            offer_doc.save(update_fields=["offer_fields", "updated_by", "updated_at"])

        had_sent_before = False
        for old_offer in OfferDocument.objects.filter(application=app, zoho_document_id__isnull=False).exclude(pk=offer_doc.pk):
            if (old_offer.status or "").lower() in ("sent", "viewed"):
                had_sent_before = True
                try:
                    recall_zoho_offer(old_offer)
                    old_offer.status = "cancelled"
                    old_offer.save(update_fields=["status", "updated_at"])
                    log_offer_letter_history(
                        old_offer,
                        action="recalled",
                        user=request.user,
                        remarks=f"Recalled before sending Offer Letter v{offer_doc.version}",
                    )
                except Exception:
                    pass

        merged_fields = offer_doc.offer_fields or {}
        zoho_only = _is_truthy(req_data.get("zoho_only"))
        result = send_offer_letter_v2_zoho(
            app,
            offer_doc=offer_doc,
            reconfirmed_joining_date=req_data.get("joining_date") or merged_fields.get("joining_date"),
            branch_address=req_data.get("branch_address") or merged_fields.get("branch_address"),
            zoho_only=zoho_only,
            extra_data=merged_fields or None,
        )
        offer_doc.refresh_from_db()
        log_offer_letter_history(
            offer_doc,
            action="resent" if had_sent_before else "sent",
            user=request.user,
            remarks=f"Offer Letter v{offer_doc.version} dispatched to candidate",
        )
        return Response(
            {
                "message": f"Offer Letter v{offer_doc.version} dispatched to candidate",
                "offer_document": self.get_serializer(offer_doc).data,
                "result": result,
            },
            status=status.HTTP_200_OK,
        )
