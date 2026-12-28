
"""
Aggregate-only onboarding analytics for the HRMS dashboard.

File:
    dashboard/onboarding_analytics.py

Public function:
    calc_onboarding_analytics(apps_qs, request=None)

Important:
- Uses the already-filtered JobApplication queryset supplied by the dashboard.
- Does not return candidate-level information.
- Does not materialize candidate records into Python lists.
- Does not expose survey answers, comments, names, emails, or IDs.
- Does not require database migrations.
"""

from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from onboarding.models import (
    JobApplicationDocument,
    OnboardingForm,
    DocumentEsignTask,
    OfferDocument,
    SurveyResponse,
    OnboardingCall,
    OnboardingTask,
    OnboardingTaskList,
)


# ---------------------------------------------------------------------
# CONSTANTS
# ---------------------------------------------------------------------

ONBOARDING_STATUSES = [
    "offer_accepted",
    "docs_pending",
    "docs_uploaded",
    "review_docs",
    "docs_approved",
    "docs_incomplete",
    "docs_unclear",
    "joining_pending",
    "joining_poned",
    "joined",
    "terminated_bgv",
    "terminated_misconduct",
    "terminated_other",
]

ACTIVE_ONBOARDING_STATUSES = [
    "offer_accepted",
    "docs_pending",
    "docs_uploaded",
    "review_docs",
    "docs_approved",
    "docs_incomplete",
    "docs_unclear",
    "joining_pending",
    "joining_poned",
    "joined",
]

COMPLETED_ESIGN_STATUSES = [
    "signed",
    "completed",
]

OPEN_ESIGN_STATUSES = [
    "pending",
    "ready",
    "sent",
    "viewed",
    "reminded",
]

TERMINAL_TASK_STATUSES = ["completed"]

TASK_STATUS_LABELS = {
    "pending": "Pending",
    "in_progress": "In Progress",
    "completed": "Completed",
    "overdue": "Overdue",
}


# ---------------------------------------------------------------------
# GENERAL HELPERS
# ---------------------------------------------------------------------

def _percentage(numerator, denominator):
    """Return a safe percentage."""
    if not denominator:
        return 0.0

    return round((numerator / denominator) * 100, 2)


def _count_applications(queryset):
    """Count distinct applications without loading application objects."""
    return queryset.values("pk").distinct().count()


def _count_related_applications(queryset, application_field):
    """
    Count distinct applications represented by a related-model queryset.

    Example:
        _count_related_applications(
            SurveyResponse.objects.filter(...),
            "job_application_id"
        )
    """
    return queryset.values(application_field).distinct().count()


def _milestone(
    name,
    eligible,
    completed,
    pending=None,
    overdue=None,
    description="",
):
    """
    Standard aggregate milestone structure.

    'eligible' is the population that has reached the milestone.
    'completed' is the number that completed it.
    'pending' and 'overdue' are operational workload indicators.
    """
    eligible = int(eligible or 0)
    completed = min(int(completed or 0), eligible)

    pending = (
        max(eligible - completed, 0)
        if pending is None
        else int(pending or 0)
    )

    overdue = int(overdue or 0)

    return {
        "name": name,
        "description": description,
        "eligible": eligible,
        "completed": completed,
        "pending": pending,
        "overdue": overdue,
        "completion_rate": _percentage(completed, eligible),
        "pending_rate": _percentage(pending, eligible),
        "overdue_rate": _percentage(overdue, eligible),
    }


def _choice_display(choices, value):
    """Get a display label from a Django choices collection."""
    return dict(choices).get(value, value.replace("_", " ").title())


def _empty_count_dict(choices):
    return {
        value: 0
        for value, _label in choices
    }


# ---------------------------------------------------------------------
# MAIN ANALYTICS FUNCTION
# ---------------------------------------------------------------------

def calc_onboarding_analytics(apps_qs, request=None):
    """
    Calculate aggregate onboarding analytics.

    apps_qs:
        The role-filtered and date-filtered JobApplication queryset
        already prepared by the dashboard view.

    request:
        Kept for backward compatibility with the previous method.
        No candidate-specific URLs or records are returned.

    Returns:
        Aggregate-only dictionary suitable for dashboard API responses.
    """

    today = timezone.localdate()
    now = timezone.now()

    # -------------------------------------------------------------
    # 1. BASE ONBOARDING POPULATION
    # -------------------------------------------------------------

    active_apps = apps_qs.filter(
        is_active=True,
        status__in=ACTIVE_ONBOARDING_STATUSES,
    )

    onboarding_apps = apps_qs.filter(
        is_active=True,
    ).filter(
        Q(status__in=ONBOARDING_STATUSES)
        | Q(joining_date__isnull=False)
    ).distinct()

    total_onboarding = _count_applications(onboarding_apps)
    total_active = _count_applications(active_apps)

    joined_apps = onboarding_apps.filter(status="joined")
    joined_count = _count_applications(joined_apps)

    joining_pending_apps = onboarding_apps.filter(
        status__in=["joining_pending", "joining_poned"]
    )
    joining_pending_count = _count_applications(joining_pending_apps)

    # Joining-date-based population is used for post-joining milestones.
    joined_date_apps = onboarding_apps.filter(
        joining_date__isnull=False,
    )

    # -------------------------------------------------------------
    # 2. PRE-BOARDING / OFFER ACCEPTANCE
    # -------------------------------------------------------------

    offer_accepted_apps = onboarding_apps.filter(
        Q(offer_accepted_date__isnull=False)
        | Q(status__in=[
            "offer_accepted",
            "docs_pending",
            "docs_uploaded",
            "review_docs",
            "docs_approved",
            "docs_incomplete",
            "docs_unclear",
            "joining_pending",
            "joining_poned",
            "joined",
            "terminated_bgv",
            "terminated_misconduct",
            "terminated_other",
        ])
    )

    offer_accepted_count = _count_applications(offer_accepted_apps)

    # -------------------------------------------------------------
    # 3. JOINING DOCUMENTS
    # -------------------------------------------------------------

    document_qs = JobApplicationDocument.objects.filter(
        job_application__in=onboarding_apps,
    )

    document_aggregate = document_qs.aggregate(
        total=Count("id"),
        approved=Count(
            "id",
            filter=Q(joining_docs_status="approved"),
        ),
        uploaded=Count(
            "id",
            filter=Q(joining_docs_status="uploaded"),
        ),
        pending=Count(
            "id",
            filter=Q(joining_docs_status="pending"),
        ),
        unclear=Count(
            "id",
            filter=Q(joining_docs_status="unclear"),
        ),
        incomplete=Count(
            "id",
            filter=Q(joining_docs_status="incomplete"),
        ),
        rejected=Count(
            "id",
            filter=Q(joining_docs_status="rejected"),
        ),
    )

    document_records = document_aggregate["total"] or 0
    documents_approved = document_aggregate["approved"] or 0

    documents_pending = (
        (document_aggregate["pending"] or 0)
        + (document_aggregate["uploaded"] or 0)
        + (document_aggregate["unclear"] or 0)
        + (document_aggregate["incomplete"] or 0)
        + (document_aggregate["rejected"] or 0)
    )

    document_issues = (
        (document_aggregate["unclear"] or 0)
        + (document_aggregate["incomplete"] or 0)
        + (document_aggregate["rejected"] or 0)
    )

    applications_with_documents = _count_related_applications(
        document_qs,
        "job_application_id",
    )

    applications_without_documents = max(
        total_onboarding - applications_with_documents,
        0,
    )

    document_eligible = total_onboarding

    documents_completed_applications = _count_applications(
        onboarding_apps.filter(
            documents__joining_docs_status="approved",
        )
    )

    documents_milestone = _milestone(
        name="Joining Documentation",
        eligible=document_eligible,
        completed=documents_completed_applications,
        pending=max(
            document_eligible - documents_completed_applications,
            0,
        ),
        overdue=0,
        description=(
            "Joining documents must be uploaded and approved before "
            "the joining process can be considered complete."
        ),
    )

    documents_milestone.update({
        "applications_with_documents": applications_with_documents,
        "applications_without_documents": applications_without_documents,
        "document_records": document_records,
        "approved_document_records": documents_approved,
        "pending_document_records": documents_pending,
        "document_issues": document_issues,
        "status_breakdown": {
            "approved": document_aggregate["approved"] or 0,
            "uploaded": document_aggregate["uploaded"] or 0,
            "pending": document_aggregate["pending"] or 0,
            "unclear": document_aggregate["unclear"] or 0,
            "incomplete": document_aggregate["incomplete"] or 0,
            "rejected": document_aggregate["rejected"] or 0,
        },
    })

    # -------------------------------------------------------------
    # 4. OFFER LETTER AND STATUTORY E-SIGN
    # -------------------------------------------------------------

    offer_qs = OfferDocument.objects.filter(
        application__in=onboarding_apps,
        is_latest=True,
    )

    offer_status_counts = {
        row["status"]: row["count"]
        for row in offer_qs.values("status").annotate(
            count=Count("id")
        )
    }

    offer_sent = sum(
        offer_status_counts.get(status, 0)
        for status in ["sent", "viewed", "signed", "completed"]
    )

    offer_completed = sum(
        offer_status_counts.get(status, 0)
        for status in COMPLETED_ESIGN_STATUSES
    )

    offer_open = sum(
        offer_status_counts.get(status, 0)
        for status in ["draft", "sent", "viewed"]
    )

    offer_declined = offer_status_counts.get("declined", 0)
    offer_failed = offer_status_counts.get("failed", 0)
    offer_expired = offer_status_counts.get("expired", 0)

    esign_qs = DocumentEsignTask.objects.filter(
        job_application__in=onboarding_apps,
    )

    esign_status_counts = {
        row["status"]: row["count"]
        for row in esign_qs.values("status").annotate(
            count=Count("id")
        )
    }

    esign_total = sum(esign_status_counts.values())

    esign_completed = sum(
        esign_status_counts.get(status, 0)
        for status in COMPLETED_ESIGN_STATUSES
    )

    esign_open = sum(
        esign_status_counts.get(status, 0)
        for status in OPEN_ESIGN_STATUSES
    )

    esign_problem = sum(
        esign_status_counts.get(status, 0)
        for status in ["declined", "expired"]
    )

    esign_applications_completed = _count_applications(
        onboarding_apps.annotate(
            total_esign=Count("esign_documents"),
        ).filter(
            total_esign__gt=0,
        ).filter(
            esign_documents__status__in=COMPLETED_ESIGN_STATUSES,
        ).exclude(
            esign_documents__status__in=[
                "pending",
                "ready",
                "sent",
                "viewed",
                "reminded",
                "declined",
                "expired",
            ]
        )
    )

    # A packet may contain multiple documents. The record-level rate is
    # therefore deliberately shown separately from application-level data.
    esign_milestone = _milestone(
        name="Offer and Statutory E-Sign",
        eligible=esign_total,
        completed=esign_completed,
        pending=esign_open,
        overdue=0,
        description=(
            "Tracks offer-letter and statutory-document signature progress. "
            "Document counts are not equivalent to employee counts."
        ),
    )

    esign_milestone.update({
        "offer_documents": {
            "total": offer_qs.count(),
            "sent": offer_sent,
            "completed": offer_completed,
            "open": offer_open,
            "declined": offer_declined,
            "failed": offer_failed,
            "expired": offer_expired,
            "status_breakdown": offer_status_counts,
        },
        "statutory_documents": {
            "total": esign_total,
            "completed": esign_completed,
            "open": esign_open,
            "problematic": esign_problem,
            "status_breakdown": esign_status_counts,
        },
        "applications_with_esign": _count_related_applications(
            esign_qs,
            "job_application_id",
        ),
        "applications_with_completed_esign": esign_applications_completed,
    })

    # -------------------------------------------------------------
    # 5. DAY 0 / JOINING READINESS / IT SETUP
    # -------------------------------------------------------------

    onboarding_form_qs = OnboardingForm.objects.filter(
        job_application__in=onboarding_apps,
    )

    forms_created = _count_related_applications(
        onboarding_form_qs,
        "job_application_id",
    )

    it_ticket_created = _count_applications(
        onboarding_apps.exclude(
            it_ticket_ref__isnull=True,
        ).exclude(
            it_ticket_ref="",
        )
    )

    it_account_active = _count_applications(
        onboarding_apps.filter(emp_account_active=True)
    )

    it_ticket_closed = _count_applications(
        onboarding_apps.filter(it_ticket_closed=True)
    )

    joining_day_eligible = _count_applications(
        onboarding_apps.filter(
            joining_date__lte=today,
        )
    )

    joining_day_completed = _count_applications(
        onboarding_apps.filter(
            status="joined",
            joining_date__lte=today,
        )
    )

    joining_day_milestone = _milestone(
        name="Joining Day and IT Readiness",
        eligible=joining_day_eligible,
        completed=joining_day_completed,
        pending=max(
            joining_day_eligible - joining_day_completed,
            0,
        ),
        overdue=_count_applications(
            onboarding_apps.filter(
                joining_date__lt=today,
            ).exclude(status="joined")
        ),
        description=(
            "Measures joining completion and operational IT readiness. "
            "An IT ticket reference indicates ticket creation, not closure."
        ),
    )

    joining_day_milestone.update({
        "onboarding_forms_created": forms_created,
        "it_tickets_created": it_ticket_created,
        "it_accounts_active": it_account_active,
        "it_tickets_closed": it_ticket_closed,
        "it_ticket_open": max(
            it_ticket_created - it_ticket_closed,
            0,
        ),
        "it_account_activation_rate": _percentage(
            it_account_active,
            joining_day_eligible,
        ),
    })

    # -------------------------------------------------------------
    # 6. DAY 30 SURVEYS
    # -------------------------------------------------------------

    day30_eligible_apps = joined_date_apps.filter(
        joining_date__lte=today - timedelta(days=30),
    )

    day30_eligible = _count_applications(day30_eligible_apps)

    day30_survey_qs = SurveyResponse.objects.filter(
        job_application__in=day30_eligible_apps,
        survey_type="30_day_candidate",
    )

    day30_hod_qs = SurveyResponse.objects.filter(
        job_application__in=day30_eligible_apps,
        survey_type="hod",
    )

    day30_candidate_responses = _count_related_applications(
        day30_survey_qs,
        "job_application_id",
    )

    day30_hod_responses = _count_related_applications(
        day30_hod_qs,
        "job_application_id",
    )

    day30_candidate_milestone = _milestone(
        name="Day 30 Candidate Feedback",
        eligible=day30_eligible,
        completed=day30_candidate_responses,
        description=(
            "Candidate satisfaction survey for employees who have "
            "completed at least 30 days."
        ),
    )

    day30_hod_milestone = _milestone(
        name="Day 30 HOD Feedback",
        eligible=day30_eligible,
        completed=day30_hod_responses,
        description=(
            "Hiring manager / HOD feedback for employees who have "
            "completed at least 30 days."
        ),
    )

    # -------------------------------------------------------------
    # 7. DAY 45 CHECK-IN
    # -------------------------------------------------------------

    day45_eligible_apps = joined_date_apps.filter(
        joining_date__lte=today - timedelta(days=45),
    )

    day45_eligible = _count_applications(day45_eligible_apps)

    day45_calls = OnboardingCall.objects.filter(
        job_application__in=day45_eligible_apps,
        call_type="d45",
    )

    day45_scheduled = _count_related_applications(
        day45_calls.filter(start_time__isnull=False),
        "job_application_id",
    )

    # A call is treated as completed only when end_time is populated.
    day45_completed = _count_related_applications(
        day45_calls.filter(end_time__isnull=False),
        "job_application_id",
    )

    day45_unscheduled = _count_related_applications(
        day45_calls.filter(start_time__isnull=True),
        "job_application_id",
    )

    day45_overdue = max(
        day45_eligible - day45_completed,
        0,
    )

    day45_milestone = _milestone(
        name="Day 45 Check-in",
        eligible=day45_eligible,
        completed=day45_completed,
        pending=max(day45_eligible - day45_completed, 0),
        overdue=day45_overdue,
        description=(
            "A Day 45 call is counted as completed only when its end time "
            "has been recorded. A scheduled meeting is not a completed call."
        ),
    )

    day45_milestone.update({
        "scheduled": day45_scheduled,
        "unscheduled": day45_unscheduled,
    })

    # -------------------------------------------------------------
    # 8. DAY 90 REVIEW AND SURVEY
    # -------------------------------------------------------------

    day90_eligible_apps = joined_date_apps.filter(
        joining_date__lte=today - timedelta(days=90),
    )

    day90_eligible = _count_applications(day90_eligible_apps)

    day90_calls = OnboardingCall.objects.filter(
        job_application__in=day90_eligible_apps,
        call_type="d90",
    )

    day90_scheduled = _count_related_applications(
        day90_calls.filter(start_time__isnull=False),
        "job_application_id",
    )

    day90_completed = _count_related_applications(
        day90_calls.filter(end_time__isnull=False),
        "job_application_id",
    )

    day90_unscheduled = _count_related_applications(
        day90_calls.filter(start_time__isnull=True),
        "job_application_id",
    )

    day90_survey_qs = SurveyResponse.objects.filter(
        job_application__in=day90_eligible_apps,
        survey_type="90_day_candidate",
    )

    day90_survey_responses = _count_related_applications(
        day90_survey_qs,
        "job_application_id",
    )

    # The final review is complete only when both the call and survey
    # have been completed. This is an aggregate intersection.
    day90_fully_completed = _count_applications(
        day90_eligible_apps.filter(
            id__in=day90_calls.filter(
                end_time__isnull=False,
            ).values("job_application_id")
        ).filter(
            id__in=day90_survey_qs.values("job_application_id")
        )
    )

    day90_milestone = _milestone(
        name="Day 90 Final Review",
        eligible=day90_eligible,
        completed=day90_fully_completed,
        pending=max(
            day90_eligible - day90_fully_completed,
            0,
        ),
        overdue=max(
            day90_eligible - day90_fully_completed,
            0,
        ),
        description=(
            "The final review is complete only when both the Day 90 call "
            "and the candidate survey are recorded."
        ),
    )

    day90_milestone.update({
        "calls_scheduled": day90_scheduled,
        "calls_completed": day90_completed,
        "calls_unscheduled": day90_unscheduled,
        "survey_responses": day90_survey_responses,
        "call_completion_rate": _percentage(
            day90_completed,
            day90_eligible,
        ),
        "survey_completion_rate": _percentage(
            day90_survey_responses,
            day90_eligible,
        ),
    })

    # -------------------------------------------------------------
    # 9. ONBOARDING TASK ANALYSIS
    # -------------------------------------------------------------

    task_qs = OnboardingTask.objects.filter(
        task_list__job_application__in=onboarding_apps,
    )

    task_counts = {
        row["status"]: row["count"]
        for row in task_qs.values("status").annotate(
            count=Count("id")
        )
    }

    total_tasks = sum(task_counts.values())

    completed_tasks = task_counts.get("completed", 0)
    pending_tasks = task_counts.get("pending", 0)
    in_progress_tasks = task_counts.get("in_progress", 0)
    explicitly_overdue_tasks = task_counts.get("overdue", 0)

    # Also identify tasks past their due date even if their status
    # has not yet been updated to "overdue".
    overdue_by_due_date = task_qs.filter(
        due_date__lt=today,
    ).exclude(
        status="completed",
    ).count()

    overdue_tasks = max(
        explicitly_overdue_tasks,
        overdue_by_due_date,
    )

    tasks_without_due_date = task_qs.filter(
        due_date__isnull=True,
    ).exclude(
        status="completed",
    ).count()

    task_completion_rate = _percentage(
        completed_tasks,
        total_tasks,
    )

    # Count applications with at least one overdue task.
    overdue_task_applications = _count_applications(
        onboarding_apps.filter(
            onboarding_task_lists__tasks__due_date__lt=today,
        ).exclude(
            onboarding_task_lists__tasks__status="completed",
        )
    )

    # -------------------------------------------------------------
    # 10. SURVEY PARTICIPATION SUMMARY
    # -------------------------------------------------------------

    all_survey_qs = SurveyResponse.objects.filter(
        job_application__in=onboarding_apps,
    )

    survey_type_counts = {
        row["survey_type"]: row["count"]
        for row in all_survey_qs.values("survey_type").annotate(
            count=Count("id")
        )
    }

    survey_type_labels = dict(SurveyResponse.SURVEY_TYPE_CHOICES)

    survey_summary = {
        "total_responses": all_survey_qs.count(),
        "by_type": [
            {
                "survey_type": survey_type,
                "survey_type_display": survey_type_labels.get(
                    survey_type,
                    survey_type.replace("_", " ").title(),
                ),
                "count": survey_type_counts.get(survey_type, 0),
            }
            for survey_type, _label in SurveyResponse.SURVEY_TYPE_CHOICES
        ],
        "candidate_day30": day30_candidate_responses,
        "hod_day30": day30_hod_responses,
        "candidate_day90": day90_survey_responses,
    }

    # -------------------------------------------------------------
    # 11. ONBOARDING CALL SUMMARY
    # -------------------------------------------------------------

    all_calls_qs = OnboardingCall.objects.filter(
        job_application__in=onboarding_apps,
    )

    call_type_counts = {
        row["call_type"]: row["count"]
        for row in all_calls_qs.values("call_type").annotate(
            count=Count("id")
        )
    }

    total_calls = all_calls_qs.count()

    scheduled_calls = all_calls_qs.filter(
        start_time__isnull=False,
    ).count()

    completed_calls = all_calls_qs.filter(
        end_time__isnull=False,
    ).count()

    unscheduled_calls = all_calls_qs.filter(
        start_time__isnull=True,
    ).count()

    call_summary = {
        "total_calls": total_calls,
        "scheduled_calls": scheduled_calls,
        "completed_calls": completed_calls,
        "unscheduled_calls": unscheduled_calls,
        "completion_rate": _percentage(
            completed_calls,
            total_calls,
        ),
        "by_type": [
            {
                "call_type": call_type,
                "call_type_display": _choice_display(
                    OnboardingCall.CALL_TYPE_CHOICES,
                    call_type,
                ),
                "count": call_type_counts.get(call_type, 0),
            }
            for call_type, _label in OnboardingCall.CALL_TYPE_CHOICES
        ],
    }

    # -------------------------------------------------------------
    # 12. DEPARTMENT-WISE AGGREGATE COMPARISON
    # -------------------------------------------------------------

    department_analysis = []

    department_rows = (
        onboarding_apps
        .values(
            "job__department_id",
            "job__department__name",
        )
        .annotate(
            total=Count("id", distinct=True),
            joined=Count(
                "id",
                filter=Q(status="joined"),
                distinct=True,
            ),
            joining_pending=Count(
                "id",
                filter=Q(status__in=[
                    "joining_pending",
                    "joining_poned",
                ]),
                distinct=True,
            ),
            documents_pending=Count(
                "id",
                filter=(
                    Q(documents__isnull=True)
                    | ~Q(documents__joining_docs_status="approved")
                ),
                distinct=True,
            ),
            it_not_active=Count(
                "id",
                filter=Q(emp_account_active=False),
                distinct=True,
            ),
        )
        .order_by("-total")
    )

    for row in department_rows:
        department_total = row["total"] or 0
        department_joined = row["joined"] or 0
        department_docs_pending = row["documents_pending"] or 0
        department_it_pending = row["it_not_active"] or 0

        department_risk_count = (
            department_docs_pending + department_it_pending
        )

        department_analysis.append({
            "department": row["job__department__name"] or "Unassigned",
            "total": department_total,
            "joined": department_joined,
            "joining_pending": row["joining_pending"] or 0,
            "documents_pending": department_docs_pending,
            "it_activation_pending": department_it_pending,
            "completion_rate": _percentage(
                department_joined,
                department_total,
            ),
            "operational_risk_indicators": department_risk_count,
        })

    # -------------------------------------------------------------
    # 13. MILESTONE COLLECTION
    # -------------------------------------------------------------

    milestones = [
        _milestone(
            name="Offer Acceptance",
            eligible=total_onboarding,
            completed=offer_accepted_count,
            description=(
                "Applications that have reached offer acceptance "
                "or a subsequent onboarding stage."
            ),
        ),
        documents_milestone,
        esign_milestone,
        joining_day_milestone,
        day30_candidate_milestone,
        day30_hod_milestone,
        day45_milestone,
        day90_milestone,
    ]

    # -------------------------------------------------------------
    # 14. BOTTLENECK ANALYSIS
    # -------------------------------------------------------------

    bottleneck_candidates = []

    for item in milestones:
        eligible = item.get("eligible", 0)
        pending = item.get("pending", 0)
        overdue = item.get("overdue", 0)

        if eligible <= 0:
            continue

        pending_rate = _percentage(pending, eligible)
        overdue_rate = _percentage(overdue, eligible)

        # The score gives more weight to overdue work than ordinary
        # pending work. It is an operational prioritization score,
        # not a statistically validated prediction.
        impact_score = round(
            (pending_rate * 0.35) + (overdue_rate * 0.65),
            2,
        )

        if pending <= 0 and overdue <= 0:
            continue

        if overdue_rate >= 30:
            severity = "critical"
        elif overdue_rate >= 15 or pending_rate >= 50:
            severity = "high"
        elif pending_rate >= 20:
            severity = "medium"
        else:
            severity = "low"

        bottleneck_candidates.append({
            "milestone": item["name"],
            "eligible": eligible,
            "pending": pending,
            "overdue": overdue,
            "pending_rate": pending_rate,
            "overdue_rate": overdue_rate,
            "impact_score": impact_score,
            "severity": severity,
        })

    bottleneck_candidates.sort(
        key=lambda item: (
            item["impact_score"],
            item["overdue"],
            item["pending"],
        ),
        reverse=True,
    )

    bottlenecks = bottleneck_candidates[:5]

    # -------------------------------------------------------------
    # 15. MANAGEMENT INSIGHTS
    # -------------------------------------------------------------

    insights = []

    if total_onboarding == 0:
        insights.append({
            "type": "info",
            "title": "No onboarding population",
            "message": (
                "There are no active onboarding applications in the "
                "selected dashboard scope."
            ),
            "metric": 0,
            "recommendation": (
                "Check the selected date range, role permissions, "
                "and onboarding application statuses."
            ),
        })

    if applications_without_documents:
        insights.append({
            "type": "warning",
            "title": "Joining documents have not been initiated",
            "message": (
                f"{applications_without_documents} applications do not "
                "have a joining-document record."
            ),
            "metric": applications_without_documents,
            "recommendation": (
                "Review the document initiation workflow and ensure "
                "document records are created when onboarding begins."
            ),
        })

    if document_issues:
        insights.append({
            "type": "warning",
            "title": "Document review is creating rework",
            "message": (
                f"{document_issues} document records are unclear, "
                "incomplete, or rejected."
            ),
            "metric": document_issues,
            "recommendation": (
                "Identify recurring document rejection reasons and "
                "improve the initial document checklist and instructions."
            ),
        })

    if esign_problem:
        insights.append({
            "type": "warning",
            "title": "Statutory e-sign exceptions",
            "message": (
                f"{esign_problem} statutory e-sign records are declined "
                "or expired."
            ),
            "metric": esign_problem,
            "recommendation": (
                "Review document preparation, signer details, and "
                "follow-up procedures before resending signature requests."
            ),
        })

    if overdue_tasks:
        insights.append({
            "type": "critical",
            "title": "Onboarding tasks are overdue",
            "message": (
                f"{overdue_tasks} tasks are overdue or have passed "
                "their due dates without completion."
            ),
            "metric": overdue_tasks,
            "recommendation": (
                "Review task ownership, due-date setting, and escalation "
                "rules. Prioritize overdue tasks before adding new work."
            ),
        })

    if tasks_without_due_date:
        insights.append({
            "type": "info",
            "title": "Tasks are missing due dates",
            "message": (
                f"{tasks_without_due_date} incomplete tasks do not "
                "have a due date."
            ),
            "metric": tasks_without_due_date,
            "recommendation": (
                "Require due dates for operational tasks so overdue "
                "work can be identified reliably."
            ),
        })

    if joining_pending_count:
        insights.append({
            "type": "warning",
            "title": "Joining is still pending",
            "message": (
                f"{joining_pending_count} applications are in "
                "joining-pending or postponed status."
            ),
            "metric": joining_pending_count,
            "recommendation": (
                "Review joining readiness, document approvals, "
                "and postponed joining dates."
            ),
        })

    if day45_eligible and day45_overdue:
        insights.append({
            "type": "warning",
            "title": "Day 45 check-ins are not being completed",
            "message": (
                f"{day45_overdue} employees in the Day 45 eligible "
                "population do not have a completed check-in."
            ),
            "metric": day45_overdue,
            "recommendation": (
                "Review the scheduling and completion process for "
                "Day 45 calls. A scheduled meeting alone is not completion."
            ),
        })

    if day90_eligible and day90_eligible > day90_fully_completed:
        insights.append({
            "type": "warning",
            "title": "Day 90 reviews are incomplete",
            "message": (
                f"{day90_eligible - day90_fully_completed} eligible "
                "employees do not have both a completed Day 90 call "
                "and a submitted Day 90 survey."
            ),
            "metric": day90_eligible - day90_fully_completed,
            "recommendation": (
                "Track the Day 90 call and survey as separate activities "
                "and close the milestone only when both are complete."
            ),
        })

    if total_tasks and task_completion_rate < 70:
        insights.append({
            "type": "warning",
            "title": "Overall task completion is low",
            "message": (
                f"Only {task_completion_rate}% of onboarding tasks "
                "are marked completed."
            ),
            "metric": task_completion_rate,
            "recommendation": (
                "Review task allocation, workload distribution, "
                "and dependencies between HR, IT, and managers."
            ),
        })

    if bottlenecks:
        top_bottleneck = bottlenecks[0]

        insights.append({
            "type": (
                "critical"
                if top_bottleneck["severity"] == "critical"
                else "warning"
            ),
            "title": "Highest-impact onboarding bottleneck",
            "message": (
                f"{top_bottleneck['milestone']} currently has "
                f"{top_bottleneck['pending']} pending and "
                f"{top_bottleneck['overdue']} overdue items "
                f"among {top_bottleneck['eligible']} eligible items."
            ),
            "metric": top_bottleneck["impact_score"],
            "recommendation": (
                "Prioritize this milestone for process review before "
                "focusing on milestones with lower operational impact."
            ),
        })

    # -------------------------------------------------------------
    # 16. EXECUTIVE SUMMARY
    # -------------------------------------------------------------

    overall_completion_rate = _percentage(
        joined_count,
        total_onboarding,
    )

    overdue_milestone_count = sum(
        item.get("overdue", 0)
        for item in milestones
    )

    pending_milestone_count = sum(
        item.get("pending", 0)
        for item in milestones
    )

    executive_summary = {
        "total_onboarding": total_onboarding,
        "active_onboarding": total_active,
        "total_joined": joined_count,
        "joining_pending": joining_pending_count,
        "overall_completion_rate": overall_completion_rate,
        "pending_milestone_actions": pending_milestone_count,
        "overdue_milestone_actions": overdue_milestone_count,
        "total_tasks": total_tasks,
        "completed_tasks": completed_tasks,
        "pending_tasks": pending_tasks,
        "in_progress_tasks": in_progress_tasks,
        "overdue_tasks": overdue_tasks,
        "task_completion_rate": task_completion_rate,
        "document_completion_rate": documents_milestone[
            "completion_rate"
        ],
        "day30_candidate_response_rate": day30_candidate_milestone[
            "completion_rate"
        ],
        "day30_hod_response_rate": day30_hod_milestone[
            "completion_rate"
        ],
        "day45_completion_rate": day45_milestone[
            "completion_rate"
        ],
        "day90_completion_rate": day90_milestone[
            "completion_rate"
        ],
    }

    # -------------------------------------------------------------
    # 17. FINAL RESPONSE
    # -------------------------------------------------------------

    return {
        "summary": executive_summary,

        "milestones": milestones,

        "bottlenecks": {
            "total_identified": len(bottleneck_candidates),
            "top_bottleneck": (
                bottlenecks[0] if bottlenecks else None
            ),
            "ranking": bottlenecks,
        },

        "insights": insights,

        "departments": {
            "total_departments": len(department_analysis),
            "comparison": department_analysis,
        },

        "surveys": survey_summary,

        "calls": call_summary,

        "tasks": {
            "total_tasks": total_tasks,
            "completed": completed_tasks,
            "pending": pending_tasks,
            "in_progress": in_progress_tasks,
            "overdue": overdue_tasks,
            "tasks_without_due_date": tasks_without_due_date,
            "completion_rate": task_completion_rate,
            "overdue_applications": overdue_task_applications,
            "by_status": [
                {
                    "status": status,
                    "status_display": TASK_STATUS_LABELS.get(
                        status,
                        status.replace("_", " ").title(),
                    ),
                    "count": task_counts.get(status, 0),
                }
                for status in [
                    "pending",
                    "in_progress",
                    "completed",
                    "overdue",
                ]
            ],
        },

        "generated_at": now.isoformat(),

        "privacy": {
            "aggregate_only": True,
            "candidate_level_data_included": False,
            "individual_survey_answers_included": False,
            "individual_task_details_included": False,
            "individual_call_details_included": False,
        },
    }
