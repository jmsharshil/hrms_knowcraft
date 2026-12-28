# onboarding/utils/esign_tasks.py

import logging
from django.utils import timezone
from onboarding.models import DocumentEsignTask
from .notifications import notify_candidate
from .task_generation import create_task
from .zoho_sign import is_manual_esign_upload, send_document_to_zoho_sign

logger = logging.getLogger(__name__)

STATUTORY_FIXED_DOC_TYPES = [
    "SA", "NDA", "ISMS_1", "ISMS_2",
]
STATUTORY_DOC_TYPES = set(STATUTORY_FIXED_DOC_TYPES) | {"BOND"}

FIXED_DOC_TYPES = [
    "SA", "NDA", "ISMS_1", "ISMS_2", "FORM_2",
    "NOMINATION_INS", "KRA", "FORM_F", "FORM_11", "IT_ASSET",
]


def is_bond_applicable(app):
    """
    Return True when an Employment Bond applies to the candidate via explicit
    `bond_required` attribute or non-negative InterviewFeedback.bond.
    """
    if getattr(app, "bond_required", False):
        return True
    try:
        from slots.models import InterviewFeedback

        for raw_bond in InterviewFeedback.objects.filter(interview__candidate=app).values_list("bond", flat=True):
            cleaned = str(raw_bond or "").strip().lower()
            if cleaned and cleaned not in {
                "no", "none", "na", "n/a", "-", "not applicable", "false", "0"
            }:
                return True
    except Exception:
        pass
    return False


def has_required_esign_preflight_fields(app):
    """
    Delegate to OnboardingForm.has_required_esign_preflight_fields().
    Missing fields block auto-dispatch of statutory docs to Zoho Sign.
    Non-statutory and pure-manual-upload flows remain unaffected.
    """
    try:
        form = getattr(app, "onboarding_form", None)
        if not form:
            return False
        return form.has_required_esign_preflight_fields()
    except Exception as e:
        logger.warning(
            "Preflight esign field check failed for %s: %s",
            getattr(app, "candidate_name", "unknown"),
            e,
        )
        return False


def required_doc_types(app):
    types = list(FIXED_DOC_TYPES)
    if is_bond_applicable(app):
        types.append("BOND")
    return types


def generate_esign_documents(app, auto_send_statutory=True):
    """
    Creates DocumentEsignTask rows for a candidate (idempotent via get_or_create).
    For statutory documents (SA, NDA, BOND, ISMS_1, ISMS_2), generates
    the PDF directly and dispatches it to Zoho Sign when `auto_send_statutory=True`
    **provided** all pre-flight fields exist on the candidate's OnboardingForm
    (see has_required_esign_preflight_fields / send_statutory_document_to_zoho).
    HANDBOOK is excluded from auto-esign (treated as manual upload). If fields
    are missing, returns ready_fallback + creates HR task; non-statutory
    documents stay 'pending' with an HR upload task until uploaded.
    """
    from django.conf import settings
    if not getattr(settings, "AUTO_SEND_ESIGN_TO_ZOHO", False):
        auto_send_statutory = False

    it_asset_meta = {}
    if app.it_ticket_ref:
        try:
            from .zoho_manageengine import ManageEngineClient
            ticket = ManageEngineClient().get_ticket(app.it_ticket_ref)
            it_asset_meta = {
                "model": ticket.get("asset_model"),
                "serial": ticket.get("asset_serial"),
            }
        except Exception as e:
            logger.warning(f"Could not pull asset details from ME ticket {app.it_ticket_ref}: {e}")

    created = []
    from .zoho_sign import send_statutory_document_to_zoho

    dispatched_names = []
    for doc_type in required_doc_types(app):
        source_meta = it_asset_meta if doc_type == "IT_ASSET" else {}
        obj, was_created = DocumentEsignTask.objects.get_or_create(
            job_application=app,
            doc_type=doc_type,
            defaults={"generated_at": timezone.now(), "source_meta": source_meta},
        )
        if was_created:
            created.append(obj)

        if doc_type in STATUTORY_DOC_TYPES and auto_send_statutory:
            if obj.status in ("sent", "reminded", "viewed", "signed", "completed"):
                continue
            # Preserve manually uploaded custom PDFs if HR already uploaded one
            if is_manual_esign_upload(obj):
                continue

            try:
                res = send_statutory_document_to_zoho(
                    candidate=app,
                    doc_type=doc_type,
                    document_task=obj,
                    is_quicksend=True,
                    zoho_only=False,
                )
                if res.get("status") == "success":
                    dispatched_names.append(obj.get_doc_type_display())
                elif res.get("status") == "ready_fallback":
                    # preflight_missing or no-creds case handled inside send_statutory...
                    pass
            except Exception as exc:
                logger.warning(f"Auto Zoho e-sign dispatch failed for {doc_type} ({app.candidate_name}): {exc}")
                if not obj.source_file:
                    create_task(
                        app,
                        f"Upload {obj.get_doc_type_display()} for e-signature",
                        description="Automatic e-sign dispatch failed; upload the source PDF "
                                     "to this document's esign task record to send via Zoho Sign.",
                        due_date=timezone.now().date(),
                    )
        elif was_created:
            # Non-statutory docs (or all docs when auto_send_statutory=False)
            # require HR to upload the source PDF.
            create_task(
                app,
                f"Upload {obj.get_doc_type_display()} for e-signature",
                description="Upload the source PDF to this document's esign task record. "
                             "It will be sent to Zoho Sign automatically once uploaded.",
                due_date=timezone.now().date(),
            )

    if dispatched_names:
        notify_candidate(
            app,
            "esign_request",
            cc=[],
            extra_context={"doc_type": ", ".join(dispatched_names)},
        )

    logger.info(f"Generated {len(created)} esign doc records for {app.candidate_name}")
    return created


def send_documents_for_esign(app, auto_send_statutory=True):
    """
    Sends DocumentEsignTask records to Zoho Sign:
      - Manually uploaded docs with status='ready' and non-empty source_file use
        send_document_to_zoho_sign(doc) (existing uploaded flow).
      - When auto_send_statutory=True, auto-generated or pending statutory docs
        (SA, NDA, BOND, ISMS_1, ISMS_2) without a manual upload use direct Zoho Sign
        PDF generation/dispatch. HANDBOOK is excluded from auto-esign.
      - When auto_send_statutory=False (used by scheduled DOJ checks), only manually
        uploaded 'ready' documents are dispatched; pending tasks are left untouched.
    """
    from django.conf import settings
    if not getattr(settings, "AUTO_SEND_ESIGN_TO_ZOHO", False):
        logger.info(
            "AUTO_SEND_ESIGN_TO_ZOHO is disabled. Skipping automatic Zoho Sign dispatch for %s.",
            app.candidate_name,
        )
        return 0

    from .zoho_sign import send_statutory_document_to_zoho

    sent_count = 0
    manually_ready_docs = app.esign_documents.filter(status="ready").exclude(source_file="")
    handled_ids = set()

    for doc in manually_ready_docs:
        is_auto_statutory = (
            auto_send_statutory
            and doc.doc_type in STATUTORY_DOC_TYPES
            and not is_manual_esign_upload(doc)
        )
        if is_auto_statutory:
            try:
                res = send_statutory_document_to_zoho(
                    candidate=app,
                    doc_type=doc.doc_type,
                    document_task=doc,
                    is_quicksend=True,
                    zoho_only=False,
                )
                handled_ids.add(doc.id)
                if res.get("status") == "success":
                    sent_count += 1
                    notify_candidate(
                        app, "esign_request",
                        cc=[],
                        extra_context={"doc_type": doc.get_doc_type_display()},
                    )
                # ready_fallback (preflight missing) is handled inside send_statutory...
            except Exception as exc:
                logger.warning(f"Direct statutory resend failed for {doc.doc_type} ({app.candidate_name}): {exc}")
            continue

        if (doc.source_meta or {}).get("auto_generated") and not auto_send_statutory and not is_manual_esign_upload(doc):
            continue

        result = send_document_to_zoho_sign(doc)
        handled_ids.add(doc.id)
        if result:
            sent_count += 1
            notify_candidate(
                app, "esign_request",
                cc=[],
                extra_context={"doc_type": doc.get_doc_type_display()},
            )

    if auto_send_statutory:
        pending_statutory = app.esign_documents.filter(
            doc_type__in=STATUTORY_DOC_TYPES,
            status__in=["pending", "ready"],
        ).exclude(id__in=handled_ids)

        for doc in pending_statutory:
            if is_manual_esign_upload(doc):
                continue
            try:
                res = send_statutory_document_to_zoho(
                    candidate=app,
                    doc_type=doc.doc_type,
                    document_task=doc,
                    is_quicksend=True,
                    zoho_only=False,
                )
                if res.get("status") == "success":
                    sent_count += 1
                    notify_candidate(
                        app, "esign_request",
                        cc=[],
                        extra_context={"doc_type": doc.get_doc_type_display()},
                    )
                # ready_fallback handled inside (creates pre-flight task)
            except Exception as exc:
                logger.warning(f"Direct statutory dispatch failed for {doc.doc_type} ({app.candidate_name}): {exc}")

    still_missing = app.esign_documents.filter(status="pending", source_file="")
    logger.info(
        f"Sent {sent_count} docs to Zoho Sign for {app.candidate_name}; "
        f"{still_missing.count()} still awaiting file upload."
    )


def send_esign_reminders(app):
    """
    DOJ+1 reminder — only fires for docs that have actually been sent to Zoho Sign
    (status='sent' or 'reminded') but are still unsigned. Docs that haven't been
    uploaded yet (status='pending') are skipped; those are HR's responsibility.
    """
    # Only remind about docs that HR has uploaded and sent — not ones pending upload
    unsigned_sent = app.esign_documents.filter(status__in=["sent", "reminded"])
    if not unsigned_sent.exists():
        logger.info(f"Esign reminder skipped for {app.candidate_name}: no sent docs found (either none uploaded yet, or all already signed).")
        return

    doc_names = [d.get_doc_type_display() for d in unsigned_sent]
    notify_candidate(app, "esign_reminder", cc=[], extra_context={"pending_docs": doc_names})
    unsigned_sent.update(status="reminded", reminder_sent_at=timezone.now())
    logger.info(f"Esign reminder sent to {app.candidate_name} for {len(doc_names)} pending docs")