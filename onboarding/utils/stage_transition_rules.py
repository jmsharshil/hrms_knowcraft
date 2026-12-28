ALLOWED_TRANSITIONS = {
    # APPLICATION
    "received": ["duplicate_rejected", "shortlisted",'rejected', 'backed_out'],
    # SHORTLISTING & INTERVIEW
    "shortlisted": ["interview_pending_1",'rejected',"interview_pending_2","interview_pending_3","interview_pending_final", "backed_out"],
    "interview_pending_1": ["interview_done_1",'rejected', 'backed_out'],
    "interview_done_1": ["interview_next_2","interview_next_3","interview_next_final", "interview_rejected_1","consolidated_result_review","interview_next_management_client",'rejected', 'backed_out'],
    "interview_next_2":["interview_pending_2","interview_rejected_1",'rejected', 'backed_out'],
    "interview_pending_2": ["interview_done_2",'rejected', 'backed_out'],
    "interview_done_2": ["interview_next_final","interview_next_3", "interview_rejected_2","consolidated_result_review","interview_next_management_client",'rejected', 'backed_out'],
    "interview_next_3":["interview_pending_3","interview_rejected_2",'rejected', 'backed_out'],
    "interview_pending_3": ["interview_done_3",'rejected', 'backed_out'],
    "interview_done_3": ["interview_next_final", "interview_rejected_3","consolidated_result_review","interview_next_management_client",'rejected', 'backed_out'],
    "interview_next_final":["interview_pending_final","interview_rejected_3",'rejected', 'backed_out'],
    "interview_pending_final": ["interview_done_final",'rejected', 'backed_out'],
    "interview_done_final": ["consolidated_result_review", "interview_rejected_final","interview_next_management_client",'rejected', 'backed_out'],
    "interview_next_management_client": ['interview_pending_management_client','interview_rejected_final', 'rejected', 'backed_out'],
    "interview_pending_management_client":["interview_done_management_client",'rejected', 'backed_out'],
    "interview_done_management_client":["consolidated_result_review","interview_rejected_management_client",'rejected', 'backed_out'],
    # APPROVAL
    "consolidated_result_review":['selected','rejected', 'backed_out'],
    "selected": ["approval_pending","rejected", "backed_out"],
    "approval_pending": ["approved", "approval_rejected", "backed_out"],
    # OFFER FLOW
    "approved": ["docs_pending", "backed_out", "rejected"],
    "docs_pending": ["docs_uploaded", "backed_out", "rejected"],
    "docs_uploaded":["review_docs", "backed_out", "rejected"],
    "review_docs": ["docs_approved", "docs_incomplete","docs_unclear", "backed_out", "rejected"],
    "docs_incomplete": ["docs_pending","docs_approved", "backed_out", "rejected"],  # reupload
    "docs_unclear": ["docs_pending","docs_approved", "backed_out", "rejected"],  # reupload
    "docs_approved": ["salary_annexure_prep","offer_pending","salary_annexure_review","approved_annexure","offer_sent", "backed_out"],
    # HR prepares salary annexure
    "salary_annexure_prep": ["salary_annexure_review","approved_annexure","offer_pending","offer_sent", "backed_out"],
    "salary_annexure_review":["salary_annexure_prep","approved_annexure","rejected_annexure","offer_pending","offer_sent", "backed_out"],
    "rejected_annexure":["salary_annexure_prep","salary_annexure_review","approved_annexure","offer_pending","offer_sent", "backed_out"],
    # HR head approves salary annexure
    # If rejected → back to salary_annexure_preparation
    "approved_annexure": ["offer_pending","offer_sent","salary_annexure_prep","salary_annexure_review", "backed_out"],
    "offer_pending": ["offer_sent","approved_annexure","salary_annexure_prep","salary_annexure_review", "backed_out"],
    "offer_sent": ["offer_accepted", "offer_rejected", "offer_pending", "salary_annexure_prep", "salary_annexure_review", "backed_out"],
    # AFTER OFFER ACCEPTANCE (allow full salary annexure revision until candidate joins)
    "offer_accepted": ["joining_pending", "salary_annexure_prep", "salary_annexure_review", "backed_out"],
    # JOINING
    "joining_pending": ["joined", "rejected", "joining_poned", "salary_annexure_prep", "salary_annexure_review", "backed_out"],
    "joining_poned": ["joined", "joining_pending", "rejected", "salary_annexure_prep", "salary_annexure_review", "backed_out"],
    # TERMINAL
    "duplicate_rejected": ["shortlisted"],
    "interview_rejected_1": ["interview_next_2","selected"],
    "interview_rejected_2": ["interview_next_3","selected" ,"interview_next_final"],
    "interview_rejected_3": ["interview_next_final","selected"],
    "interview_rejected_final": ["selected"],
    "interview_rejected_management_client":['selected'],
    "approval_rejected": ["selected","approval_pending"],
    "offer_rejected": ["selected"],
    "joined": ["terminated_bgv", "terminated_misconduct", "terminated_other", "backed_out"],
    "rejected": ["selected"],
    "backed_out": ["selected"],
    # POST-JOINING TERMINATION (terminal — no forward transitions)
    "terminated_bgv": [],
    "terminated_misconduct": [],
    "terminated_other": [],
}

def validate_transition(old, new):
    """
    Validate if a stage transition is allowed according to ALLOWED_TRANSITIONS.
    Returns (True, None) if valid.
    Returns (False, "reason") if invalid.
    """

    # If same stage → allowed (idempotent)
    if old == new:
        return True, None

    # Unknown stages
    if old not in ALLOWED_TRANSITIONS:
        return False, f"Unknown current stage: {old}"

    if new not in ALLOWED_TRANSITIONS:
        return False, f"Unknown new stage: {new}"

    allowed = ALLOWED_TRANSITIONS.get(old, [])

    if new in allowed:
        return True, None

    # Build helpful explanation
    reason = (
        f"Invalid transition: '{old}' → '{new}'. "
        f"Allowed next stages: {', '.join(allowed) or 'None (terminal stage)'}."
    )
    return False, reason


AUTO_NEXT = {
    "approved": "docs_pending",
    # "docs_approved": "salary_annexure_prep",
    "resignation_uploaded":"resignation_review",
    "docs_uploaded":"review_docs",
    "offer_accepted": "joining_pending"
    # "joining_postponed": "joining_pending",
}

def get_auto_next(stage):
    return AUTO_NEXT.get(stage)
