import json
import uuid
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework import status, viewsets
from rest_framework.decorators import action
from django.utils.dateparse import parse_date
from dateutil import parser
from django.utils import timezone
from django.db.models import Count, Avg, Q, F, Sum, Case, When, IntegerField, FloatField, ExpressionWrapper, DurationField, OuterRef, Subquery
from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models.functions import TruncMonth, TruncDate, Coalesce
from datetime import timedelta
from collections import defaultdict
import statistics

from jobs.models import Job, JobApplication, JobAssignmentHistory, Application, ReferralApplication
from mrf.models import MRF, MRFApproval, Department, Designation
from booking.models import Booking
from slots.models import InterviewFeedback, Interviewer
from onboarding.models import ApprovalNote, SalaryAnnexure, JobApplicationDocument, OfferDocument
from accounts.models import User
from .models import RecruitmentCost, CandidateExperienceFeedback
from .serializers import (
    RecruitmentCostSerializer,
    CandidateExperienceFeedbackSerializer,
    CandidateExperienceFeedbackSubmitSerializer,
)
from .utils import (
    calc_stage_passthrough_rates,
    calc_stage_turnaround_time,
    calc_offer_to_join_ratio,
    calc_interview_no_show_reschedule,
    calc_cost_per_hire,
    calc_source_quality,
    calc_aging_by_stage,
    calc_offer_analytics,
    calc_recruiter_productivity,
    calc_candidate_experience,
    calc_joining_tat,
    calc_esign_analytics
)

from accounts.serializers import UserSerializer

# def safe_parse_date(date_str):
#     """
#     Parses a date string into a date object.
#     Prefers Django's strict ISO parser (YYYY-MM-DD) to avoid dayfirst
#     ambiguity for single-digit day/month values (e.g. 2026-03-01).
#     Falls back to dateutil for non-ISO formats.
#     """
#     if not date_str:
#         return None
#     # Try strict ISO format first (handles single-digit days/months correctly)
#     from django.utils.dateparse import parse_date as django_parse_date
#     result = django_parse_date(date_str)
#     if result is not None:
#         return result
#     # Fallback: try dateutil for other formats (DD/MM/YYYY, etc.)
#     try:
#         return parser.parse(date_str, dayfirst=True).date()
#     except (ValueError, TypeError, OverflowError):
#         return None

def safe_parse_date(date_str):
    """
    Parses a date string into a date object.
    Handles single-digit months/days like 2026-5-1 correctly.
    Also strips time components from ISO 8601 strings like 2026-03-01T00:00:00Z.
    """
    if not date_str:
        return None
    try:
        from datetime import datetime
        # Strip any time component before processing (handles ISO 8601 datetimes)
        date_only = date_str.strip().split('T')[0].split(' ')[0]
        # Normalize by splitting and zero-padding each part
        parts = date_only.replace('/', '-').split('-')
        if len(parts) == 3:
            if len(parts[0]) == 4:
                # Format: YYYY-M-D or YYYY-MM-DD
                normalized = f"{parts[0]}-{parts[1].zfill(2)}-{parts[2].zfill(2)}"
            else:
                # Format: D-M-YYYY or DD-MM-YYYY
                normalized = f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"
            return datetime.strptime(normalized, "%Y-%m-%d").date()
        # fallback for any other format
        return parser.parse(date_str, dayfirst=True).date()
    except (ValueError, TypeError, OverflowError):
        return None

def parse_multi_uuid_params(query_params, param_names):
    """
    Safely extract and validate a list of UUID strings from query parameters.
    Handles:
      - Repeated params: ?designation=X&designation=Y
      - Comma-separated: ?designation=X,Y
      - Array notation: ?designation[]=X&designation[]=Y or ?designation[]=X,Y
      - Alternate param names (e.g. designation_id, designation_ids)
    Strips whitespace and verifies each item is a valid UUID to prevent ORM 500 errors.
    """
    raw_values = []
    for name in param_names:
        for val in query_params.getlist(name):
            if val is not None:
                for item in str(val).split(','):
                    cleaned = item.strip()
                    if cleaned and cleaned not in raw_values:
                        raw_values.append(cleaned)
    valid_uuids = []
    for item in raw_values:
        try:
            valid_uuids.append(str(uuid.UUID(item)))
        except (ValueError, AttributeError, TypeError):
            continue
    return valid_uuids

class IsDashboardUser:
    """Inline permission mixin – admin or hr_manager only."""

    def check_dashboard_permission(self, request):
        return (
            request.user
            and request.user.is_authenticated
        )


# ══════════════════════════════════════════════════════════════
# MAIN DASHBOARD API – single GET endpoint
# ══════════════════════════════════════════════════════════════
class DashboardAPIView(APIView):
    """
    GET /api/dashboard/
    Returns all 10 recruitment metrics in one JSON response.

    Optional query params for filtering:
      - user_id      : UUID of a recruiter/consultancy for performance
      - job_id       : UUID of a specific job
      - department_id: UUID of a department
      - date_from    : YYYY-MM-DD
      - date_to      : YYYY-MM-DD
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if user.role not in ('admin', 'hr_manager'):
            return Response(
                {"detail": "Only admin and HR managers can access the dashboard."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # ── base querysets scoped to company ──
        # Admin and HR managers can see all records (including private ones)
        jobs_qs = Job.objects.filter(company=user.company, is_active=True)
        apps_qs = JobApplication.objects.filter(job__company=user.company, is_active=True)

        # ── optional filters ──
        user_id = request.query_params.get('user_id')
        job_id = request.query_params.get('job_id')
        department_id = request.query_params.get('department_id')
        date_from_str = request.query_params.get('date_from')
        date_to_str = request.query_params.get('date_to')
        date_from = safe_parse_date(date_from_str)
        date_to = safe_parse_date(date_to_str)

        target_user = None
        if user_id:
            try:
                target_user = User.objects.get(id=user_id, company=user.company)
            except User.DoesNotExist:
                return Response({"detail": "Invalid user_id"}, status=status.HTTP_400_BAD_REQUEST)

        if job_id:
            jobs_qs = jobs_qs.filter(id=job_id)
            apps_qs = apps_qs.filter(job_id=job_id)

        if department_id:
            jobs_qs = jobs_qs.filter(department_id=department_id)
            apps_qs = apps_qs.filter(job__department_id=department_id)

        from datetime import datetime, time
        from django.utils import timezone
        
        if date_from:
            dt_from = timezone.make_aware(datetime.combine(date_from, time.min))
            apps_qs = apps_qs.filter(created_at__gte=dt_from)
            jobs_qs = jobs_qs.filter(created_at__gte=dt_from)

        if date_to:
            dt_to = timezone.make_aware(datetime.combine(date_to, time.max))
            apps_qs = apps_qs.filter(created_at__lte=dt_to)
            jobs_qs = jobs_qs.filter(created_at__lte=dt_to)

        if user_id:
            if target_user.role == 'consultancy':
                assignment_q = Q(assigned_to_consultancy_id=user_id) | Q(assigned_consultancies__id=user_id)
                jobs_qs = jobs_qs.filter(assignment_q)
                apps_qs = apps_qs.filter(Q(submitted_by_id=user_id) | Q(job__assigned_to_consultancy_id=user_id) | Q(job__assigned_consultancies__id=user_id))
            elif target_user.role in ['hr', 'hr_manager']:
                jobs_qs = jobs_qs.filter(Q(assigned_to_internal_hr_id=user_id) | Q(assigned_internal_hrs__id=user_id) | Q(posted_by_id=user_id))
                apps_qs = apps_qs.filter(Q(submitted_by_id=user_id) | Q(job__assigned_to_internal_hr_id=user_id) | Q(job__assigned_internal_hrs__id=user_id))
            else:
                assignment_q = (
                    Q(assigned_to_consultancy_id=user_id) |
                    Q(assigned_consultancies__id=user_id) |
                    Q(assigned_to_internal_hr_id=user_id) |
                    Q(assigned_internal_hrs__id=user_id) |
                    Q(assigned_by_id=user_id) |
                    Q(posted_by_id=user_id) |
                    Q(closed_by_id=user_id)
                )
                jobs_qs = jobs_qs.filter(assignment_q)
                apps_qs = apps_qs.filter(
                    Q(submitted_by_id=user_id) |
                    Q(job__assigned_to_consultancy_id=user_id) |
                    Q(job__assigned_consultancies__id=user_id) |
                    Q(job__assigned_to_internal_hr_id=user_id) |
                    Q(job__assigned_internal_hrs__id=user_id)
                )

        # ── referral querysets ──
        referral_filter = Q()
        from datetime import datetime, time
        from django.utils import timezone
        if date_from:
            dt_from = timezone.make_aware(datetime.combine(date_from, time.min))
            referral_filter &= Q(created_at__gte=dt_from)
        if date_to:
            dt_to = timezone.make_aware(datetime.combine(date_to, time.max))
            referral_filter &= Q(created_at__lte=dt_to)
        
        if department_id:
            try:
                dept_name = Department.objects.get(id=department_id).name
                referral_filter &= Q(referral_department=dept_name)
            except (Department.DoesNotExist, ValidationError, ValueError):
                referral_filter &= Q(referral_department=department_id)
        
        if user_id and target_user:
            # Filter by referrer email (correct field) instead of UUID
            referral_filter &= Q(referral_email=target_user.email)
            
        referral_qs = ReferralApplication.objects.filter(referral_filter).distinct()

        # ── compute all metrics ──
        data = {
            "user_details": UserSerializer(target_user).data if target_user else UserSerializer(user).data,
            "stage_passthrough_rates": calc_stage_passthrough_rates(apps_qs),
            "stage_turnaround_time": calc_stage_turnaround_time(apps_qs),
            "offer_to_join_ratio": calc_offer_to_join_ratio(apps_qs),
            "interview_no_show_reschedule": calc_interview_no_show_reschedule(apps_qs),
            "cost_per_hire": calc_cost_per_hire(jobs_qs),
            "source_quality": calc_source_quality(apps_qs),
            "aging_by_stage": calc_aging_by_stage(apps_qs),
            "offer_analytics": calc_offer_analytics(apps_qs),
            "recruiter_productivity": calc_recruiter_productivity(apps_qs),
            "candidate_experience": calc_candidate_experience(apps_qs),
            "referral_stats": {
                "total": referral_qs.count(),
                "by_department": [
                    {"department": r['referral_department'] or 'Unknown', "count": r['count']}
                    for r in referral_qs.values('referral_department').annotate(count=Count('id')).order_by('-count')
                ]
            },
            "approval_note_stats": {
                "total": ApprovalNote.objects.filter(candidate__in=apps_qs).count(),
                "by_status": [
                    {
                        "status": item['status'],
                        "status_display": dict(ApprovalNote.STATUS_CHOICES).get(item['status'], item['status']),
                        "count": item['count']
                    }
                    for item in ApprovalNote.objects.filter(candidate__in=apps_qs).values('status').annotate(count=Count('id')).order_by('-count')
                ]
            },
            "salary_annexure_stats": {
                "total": SalaryAnnexure.objects.filter(job_application__in=apps_qs).count(),
                "by_status": [
                    {
                        "status": item['status'],
                        "status_display": dict(SalaryAnnexure.STATUS_CHOICES).get(item['status'], item['status']),
                        "count": item['count']
                    }
                    for item in SalaryAnnexure.objects.filter(job_application__in=apps_qs).values('status').annotate(count=Count('id')).order_by('-count')
                ]
            },
            "esign_stats": calc_esign_analytics(apps_qs),
        }

        assigned_jobs_list = []
        if user_id:
            # Annotate with application count
            annotated_jobs = jobs_qs.select_related('department').annotate(
                number_of_applications=Count('applications')  # related_name='applications' on JobApplication.job
            ).order_by('-created_at')[:50]  # Recent first, limit 50

            for job in annotated_jobs:
                assigned_jobs_list.append({
                    'id': job.id,
                    'job_title': job.job_title or 'Unknown',
                    'department_name': getattr(job.department, 'name', None) or 'Unknown',  # Assumes department.name
                    'status': job.status or 'Unknown',
                    'created_at': job.created_at.isoformat() if job.created_at else None,
                    'number_of_applications': job.number_of_applications,
                    'assigned_to': target_user.role,  # Simple role indicator; enhance if needed (e.g., full user details)
                    # Optional: Add more like 'posted_by_id', 'closed_at', etc.
                })
            data["assigned_jobs"] = assigned_jobs_list

        # Special case for recruiter productivity when filtering by specific user (consultancy/hr)
        if target_user and target_user.role in ('consultancy', 'hr', 'hr_manager'):
            now = timezone.now()
            week_start = now - timedelta(days=now.weekday())
            month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

            total_cvs = apps_qs.count()
            cvs_this_week = apps_qs.filter(created_at__gte=week_start).count()

            interview_statuses = [
                'interview_pending_1', 'interview_done_1',
                'interview_pending_2', 'interview_done_2',
                'interview_pending_3', 'interview_done_3',
                'interview_pending_final', 'interview_done_final',
                'interview_pending_management_client', 'interview_done_management_client',
            ]
            interviews_this_week = apps_qs.filter(
                created_at__gte=week_start,
                status__in=interview_statuses
            ).count()

            offer_statuses = ['offer_sent', 'offer_accepted', 'offer_rejected']
            offers_this_month = apps_qs.filter(
                created_at__gte=month_start,
                status__in=offer_statuses
            ).count()

            data["recruiter_productivity"] = {
                "recruiters": [{
                    "recruiter_id": str(target_user.id),
                    "recruiter_name": target_user.name or "N/A",
                    "recruiter_email": target_user.email or "N/A",
                    "total_cvs": total_cvs,
                    "cvs_this_week": cvs_this_week,
                    "interviews_this_week": interviews_this_week,
                    "offers_this_month": offers_this_month,
                }]
        }

        return Response(data, status=status.HTTP_200_OK)


# ══════════════════════════════════════════════════
# BASE ANALYTICS LOGIC (Shared by all roles)
# ══════════════════════════════════════════════════
class BaseAnalyticsView(APIView):
    """
    Base view providing common filtering and calculation methods for role-specific analytics.
    """
    permission_classes = [IsAuthenticated]

    def get_common_querysets(self, request):
        user = request.user
        company = user.company
        
        # 1. Base Role-Based Filters
        role_mrf_q, role_job_q, role_app_q = self.get_role_filters(user)

        # 2. Parse query params
        date_from_str = request.query_params.get('date_from')
        date_to_str = request.query_params.get('date_to')

        # Multi-value job filter: ?job=X&job=Y  or  ?job_ids=X,Y or ?job_id=...
        job_keys = ['job', 'job_id', 'job_ids', 'job[]', 'job_ids[]']
        has_job_param = any(k in request.query_params for k in job_keys)
        job_ids = parse_multi_uuid_params(request.query_params, job_keys)

        # Multi-value source filter: ?source=X&source=Y  or  ?sources=X,Y or ?source[]...
        source_keys = ['source', 'sources', 'source[]', 'sources[]']
        has_source_param = any(k in request.query_params for k in source_keys)
        sources = []
        for name in source_keys:
            for val in request.query_params.getlist(name):
                if val is not None:
                    for s in str(val).split(','):
                        cleaned = s.strip()
                        if cleaned and cleaned not in sources:
                            sources.append(cleaned)
        source_filter = sources[0] if sources else None

        # Multi-value department filter: ?department=X&department=Y  or  ?department=X,Y or ?department_id=...
        dept_keys = ['department', 'department_id', 'department_ids', 'department[]', 'department_ids[]']
        has_dept_param = any(k in request.query_params for k in dept_keys)
        department_ids = parse_multi_uuid_params(request.query_params, dept_keys)

        # Multi-value designation filter: ?designation=X&designation=Y  or  ?designation=X,Y or ?designation_id=...
        desig_keys = ['designation', 'designation_id', 'designation_ids', 'designation[]', 'designation_ids[]']
        has_desig_param = any(k in request.query_params for k in desig_keys)
        designation_ids = parse_multi_uuid_params(request.query_params, desig_keys)

        date_from = safe_parse_date(date_from_str)
        date_to = safe_parse_date(date_to_str)

        # Date filter Q — use timezone-aware datetime boundaries to correctly
        # capture records on the exact date_from / date_to days.
        from datetime import datetime, time
        from django.utils import timezone
        date_filter = Q()
        if date_from:
            dt_from = timezone.make_aware(datetime.combine(date_from, time.min))
            date_filter &= Q(created_at__gte=dt_from)
        if date_to:
            dt_to = timezone.make_aware(datetime.combine(date_to, time.max))
            date_filter &= Q(created_at__lte=dt_to)

        # User filter Q (validation)
        # Supports both ?user_id=X (single, backward-compat) and ?user_ids=X,Y,Z (multi-user)
        target_user = None       # single target (kept for backward compat)
        target_users = []        # list of all target users
        target_user_ids = []     # list of raw UUIDs

        user_param_keys = ['user_ids', 'user_id', 'user_ids[]', 'user[]']
        raw_user_ids = []
        for name in user_param_keys:
            for val in request.query_params.getlist(name):
                if val is not None:
                    for uid in str(val).split(','):
                        cleaned = uid.strip()
                        if cleaned and cleaned not in raw_user_ids:
                            raw_user_ids.append(cleaned)

        for uid in raw_user_ids:
            try:
                u = User.objects.get(id=uid, company=company)
                target_users.append(u)
                target_user_ids.append(str(u.id))
            except (User.DoesNotExist, DjangoValidationError, ValueError):
                return None, f"Invalid user_id: {uid}"

        if target_users:
            target_user = target_users[0]  # primary target (backward compat for single)

        # Determine if ALL selected users are consultancies (hide internal sections)
        all_consultancy = bool(target_users) and all(u.role == 'consultancy' for u in target_users)

        # 3. MRF queryset (Filtered by Period Activity)
        # Admins and HR managers see all records including private ones
        mrf_base_filter = Q(company=company) & role_mrf_q & Q(is_active=True)
        if has_job_param:
            if job_ids:
                mrf_base_filter &= Q(job__id__in=job_ids)
            else:
                mrf_base_filter &= Q(id=None)
        if has_dept_param:
            if department_ids:
                mrf_base_filter &= Q(department_id__in=department_ids)
            else:
                mrf_base_filter &= Q(id=None)
        if has_desig_param:
            if designation_ids:
                mrf_base_filter &= Q(designation_id__in=designation_ids)
            else:
                mrf_base_filter &= Q(id=None)
        if target_user_ids and not all_consultancy:
            # For consultancy-only targets, MRF section is skipped entirely later;
            # for others, filter MRFs they requested or approved
            mrf_base_filter &= (
                Q(requested_by_id__in=target_user_ids) |
                Q(approvals__approver_id__in=target_user_ids)
            )
        elif all_consultancy:
            # Consultancies don't raise MRFs; return empty
            mrf_base_filter &= Q(id=None)

        mrf_qs = MRF.objects.filter(mrf_base_filter & date_filter).distinct()

        # 4. Job queryset
        # Base filter includes company, role, dept, desig, and user but NO date
        job_base_filter = Q(company=company) & role_job_q & Q(is_active=True)
        if has_job_param:
            if job_ids:
                job_base_filter &= Q(id__in=job_ids)
            else:
                job_base_filter &= Q(id=None)
        if has_dept_param:
            if department_ids:
                job_base_filter &= Q(department_id__in=department_ids)
            else:
                job_base_filter &= Q(id=None)
        if has_desig_param:
            if designation_ids:
                job_base_filter &= Q(designation_id__in=designation_ids)
            else:
                job_base_filter &= Q(id=None)
        if target_user_ids:
            # Build a union Q across all selected users by role
            assignment_q = Q(id=None)
            for tu in target_users:
                uid = str(tu.id)
                if tu.role == 'consultancy':
                    assignment_q |= (
                        Q(assigned_to_consultancy_id=uid) |
                        Q(assigned_consultancies__id=uid)
                    )
                elif tu.role in ['hr', 'hr_manager']:
                    assignment_q |= (
                        Q(assigned_to_internal_hr_id=uid) |
                        Q(assigned_internal_hrs__id=uid) |
                        Q(posted_by_id=uid)
                    )
                else:
                    assignment_q |= (
                        Q(assigned_to_consultancy_id=uid) |
                        Q(assigned_consultancies__id=uid) |
                        Q(assigned_to_internal_hr_id=uid) |
                        Q(assigned_internal_hrs__id=uid) |
                        Q(assigned_by_id=uid) |
                        Q(posted_by_id=uid) |
                        Q(closed_by_id=uid)
                    )
            job_base_filter &= assignment_q

        # broad_job_qs: Used for activity tracking (apps, notes) across all relevant jobs
        broad_job_qs = Job.objects.filter(job_base_filter).distinct()

        # job_qs: Used for "Job Analytics" (new jobs created in period)
        job_period_filter = job_base_filter & date_filter
        job_qs = Job.objects.filter(job_period_filter).distinct()

        # 5. JobApplication queryset (Filtered by Period Activity)
        app_filter = Q(job__in=broad_job_qs) & date_filter & role_app_q & Q(is_active=True)
        if has_source_param:
            if sources:
                app_filter &= Q(source__in=sources)
            else:
                app_filter &= Q(id=None)
        if target_user_ids:
            user_app_q = Q(id=None)
            for tu in target_users:
                uid = str(tu.id)
                if tu.role == 'consultancy':
                    user_app_q |= (
                        Q(submitted_by_id=uid) |
                        Q(application_link__created_by_id=uid)
                    )
                elif tu.role in ['hr', 'hr_manager', 'admin']:
                    user_app_q |= (
                        Q(submitted_by_id=uid) |
                        Q(job__assigned_to_internal_hr_id=uid) |
                        Q(job__assigned_internal_hrs__id=uid) |
                        Q(job__posted_by_id=uid) |
                        Q(job__closed_by_id=uid)
                    )
                else:
                    user_app_q |= (
                        Q(submitted_by_id=uid) |
                        Q(job__assigned_to_consultancy_id=uid) |
                        Q(job__assigned_consultancies__id=uid) |
                        Q(job__assigned_to_internal_hr_id=uid) |
                        Q(job__assigned_internal_hrs__id=uid) |
                        Q(job__posted_by_id=uid) |
                        Q(job__closed_by_id=uid) |
                        Q(job__mrf__requested_by_id=uid)
                    )
            app_filter &= user_app_q
        app_qs = JobApplication.objects.filter(app_filter).distinct()

        # 6. Platform Application queryset (LinkedIn, Indeed, etc.)
        job_titles = list(broad_job_qs.values_list('job_title', flat=True))
        platform_job_q = Q(job__in=broad_job_qs)
        platform_orphan_q = Q(job__isnull=True, position_title__in=job_titles)
        platform_app_filter = (platform_job_q | platform_orphan_q) & date_filter & Q(is_active=True)

        if has_source_param:
            if sources:
                platform_app_filter &= Q(source__in=sources)
            else:
                platform_app_filter &= Q(id=None)
        if target_user_ids:
            if all_consultancy:
                platform_app_qs = Application.objects.none()
            else:
                access_q = Q(id=None)
                for tu in target_users:
                    uid = str(tu.id)
                    if tu.role in ['hr', 'hr_manager', 'admin']:
                        access_q |= (
                            Q(job__assigned_to_internal_hr_id=uid) |
                            Q(job__assigned_internal_hrs__id=uid) |
                            Q(job__posted_by_id=uid) |
                            Q(job__closed_by_id=uid)
                        )
                    else:
                        access_q |= (
                            Q(job__assigned_to_consultancy_id=uid) |
                            Q(job__assigned_consultancies__id=uid) |
                            Q(job__assigned_to_internal_hr_id=uid) |
                            Q(job__assigned_internal_hrs__id=uid) |
                            Q(job__posted_by_id=uid) |
                            Q(job__closed_by_id=uid)
                        )
                platform_app_filter &= (access_q | platform_orphan_q)
                platform_app_qs = Application.objects.filter(platform_app_filter).distinct()
        else:
            platform_app_qs = Application.objects.filter(platform_app_filter).distinct()

        referral_filter = date_filter
        if has_dept_param:
            if department_ids:
                try:
                    dept_names = list(
                        Department.objects.filter(id__in=department_ids)
                        .values_list('name', flat=True)
                    )
                    if dept_names:
                        referral_filter &= Q(referral_department__in=dept_names)
                    else:
                        referral_filter &= Q(id=None)
                except Exception:
                    referral_filter &= Q(id=None)
            else:
                referral_filter &= Q(id=None)

        if has_desig_param:
            if designation_ids:
                try:
                    desig_names = list(
                        Designation.objects.filter(id__in=designation_ids)
                        .values_list('name', flat=True)
                    )
                    if desig_names:
                        referral_filter &= Q(referral_designation__in=desig_names)
                    else:
                        referral_filter &= Q(id=None)
                except Exception:
                    referral_filter &= Q(id=None)
            else:
                referral_filter &= Q(id=None)

        if has_job_param:
            if job_titles:
                referral_filter &= Q(position_title__in=job_titles)
            else:
                referral_filter &= Q(id=None)

        if has_source_param:
            ref_sources = {'referral', 'employee_referral', 'referrals'}
            if not any(s.lower() in ref_sources for s in sources):
                referral_filter &= Q(id=None)

        if target_user_ids:
            # Filter referrals by any of the target users' emails
            target_emails = [u.email for u in target_users if u.email]
            if target_emails:
                referral_filter &= Q(referral_email__in=target_emails)

        referral_qs = ReferralApplication.objects.filter(referral_filter & Q(is_active=True)).distinct()

        return {
            "mrf_qs": mrf_qs,
            "job_qs": job_qs,
            "broad_job_qs": broad_job_qs,
            "app_qs": app_qs,
            "platform_app_qs": platform_app_qs,
            "referral_qs": referral_qs,
            "company": company,
            "user": user,
            "target_user": target_user,
            "target_users": target_users,
            "all_consultancy": all_consultancy,
            "date_filter": date_filter,
            "date_from": date_from,
            "date_to": date_to,
            "department_ids": department_ids,
            "designation_ids": designation_ids,
        }, None

    def get_role_filters(self, user):

        # Default filters (Admin level)
        return Q(), Q(), Q()

    # SECTION CALCULATION METHODS ---------------------------------
    
    def calc_mrf_analytics(self, mrf_qs, department_ids=None, designation_ids=None):
        section1 = {}
        agg = mrf_qs.aggregate(
            total_mrf_raised=Count('id'),
            total_approved=Count('id', filter=Q(status__in=['approved', 'filled', 'joining_pending'])),
            total_rejected=Count('id', filter=Q(status='rejected')),
            total_on_hold=Count('id', filter=Q(status='on_hold')),
            total_pending=Count('id', filter=~Q(status__in=['approved', 'filled', 'joining_pending', 'rejected', 'on_hold'])),
            pending_level_1=Count('id', filter=Q(status='pending_level_1')),
            pending_level_2=Count('id', filter=Q(status='pending_level_2')),
            pending_level_3=Count('id', filter=Q(status='pending_level_3')),
        )
        section1.update(agg)

        # Calculate transition time between levels:
        # Level 1: mrf.submitted_at to level 1 approval
        # Level 2: level 1 approval to level 2 approval
        # Level 3: level 2 approval to level 3 approval
        approvals = MRFApproval.objects.filter(
            mrf__in=mrf_qs,
            action='approved'
        ).values('mrf_id', 'level', 'created_at', 'mrf__submitted_at')

        mrf_approval_times = defaultdict(dict)
        mrf_submitted_at = {}
        for app in approvals:
            mrf_id = app['mrf_id']
            level = app['level']
            mrf_approval_times[mrf_id][level] = app['created_at']
            if app['mrf__submitted_at']:
                mrf_submitted_at[mrf_id] = app['mrf__submitted_at']

        level_durations = defaultdict(list)
        for mrf_id, times in mrf_approval_times.items():
            submitted = mrf_submitted_at.get(mrf_id)
            if not submitted:
                continue
            
            # Level 1: submitted_at -> level 1
            if 1 in times:
                dur = (times[1] - submitted).total_seconds()
                if dur >= 0:
                    level_durations[1].append(dur)
            
            # Level 2: level 1 -> level 2 (fallback to submitted_at if level 1 is missing)
            if 2 in times:
                start = times.get(1, submitted)
                dur = (times[2] - start).total_seconds()
                if dur >= 0:
                    level_durations[2].append(dur)
                
            # Level 3: level 2 -> level 3 (fallback to level 1, then submitted_at)
            if 3 in times:
                start = times.get(2, times.get(1, submitted))
                dur = (times[3] - start).total_seconds()
                if dur >= 0:
                    level_durations[3].append(dur)

        approval_funnel = []
        for level in range(1, 4):
            durations = level_durations.get(level, [])
            if durations:
                avg_seconds = sum(durations) / len(durations)
                avg_days = round(avg_seconds / 86400, 2)
            else:
                avg_days = 0
            approval_funnel.append({'level': level, 'avg_time_days': avg_days})
        section1['approval_funnel'] = approval_funnel

        total_jobs_from_mrf = Job.objects.filter(mrf__in=mrf_qs).count()
        section1['mrf_to_job_conversion_rate'] = round((total_jobs_from_mrf / section1['total_mrf_raised'] * 100), 2) if section1['total_mrf_raised'] else 0

        approved_mrfs = mrf_qs.filter(status__in=['approved', 'filled', 'joining_pending'])
        if approved_mrfs.exists():
            durations = []
            for mrf in approved_mrfs:
                if mrf.approved_at and mrf.submitted_at:
                    td = (mrf.approved_at - mrf.submitted_at).total_seconds() / 86400
                    if td >= 0:
                        durations.append(td)
            section1['avg_mrf_approval_time_days'] = round(sum(durations) / len(durations), 2) if durations else 0
        else:
            section1['avg_mrf_approval_time_days'] = 0

        dept_stats = mrf_qs.values('department__name').annotate(count=Count('id')).order_by('-count')
        mrf_by_dept = []
        for d in dept_stats:
            dept_name = d['department__name']
            dept_mrfs = approved_mrfs.filter(department__name=dept_name)
            durations = []
            for mrf in dept_mrfs:
                if mrf.approved_at and mrf.submitted_at:
                    td = (mrf.approved_at - mrf.submitted_at).total_seconds() / 86400
                    if td >= 0:
                        durations.append(td)
            avg_days = round(sum(durations) / len(durations), 2) if durations else 0
            mrf_by_dept.append({'department': dept_name, 'count': d['count'], 'avg_approval_time_days': avg_days})
        section1['mrf_by_department'] = mrf_by_dept

        # mrf_by_designation should only be seen if department or designation filter is applied
        if department_ids is None and hasattr(self, 'request') and self.request:
            department_ids = parse_multi_uuid_params(self.request.query_params, ['department', 'department_id', 'department_ids', 'department[]', 'department_ids[]'])

        if designation_ids is None and hasattr(self, 'request') and self.request:
            designation_ids = parse_multi_uuid_params(self.request.query_params, ['designation', 'designation_id', 'designation_ids', 'designation[]', 'designation_ids[]'])

        if department_ids or designation_ids:
            desig_stats = mrf_qs.values('designation__name').annotate(count=Count('id')).order_by('-count')
            mrf_by_desig = []
            for d in desig_stats:
                desig_name = d['designation__name'] or 'Unknown'
                desig_mrfs = approved_mrfs.filter(designation__name=desig_name)
                durations = []
                for mrf in desig_mrfs:
                    if mrf.approved_at and mrf.submitted_at:
                        td = (mrf.approved_at - mrf.submitted_at).total_seconds() / 86400
                        if td >= 0:
                            durations.append(td)
                avg_days = round(sum(durations) / len(durations), 2) if durations else 0
                mrf_by_desig.append({'designation': desig_name, 'count': d['count'], 'avg_approval_time_days': avg_days})
            section1['mrf_by_designation'] = mrf_by_desig

        month_stats = mrf_qs.annotate(month=TruncMonth('created_at')).values('month').annotate(count=Count('id')).order_by('month')
        section1['mrf_by_month'] = [{'month': m['month'].strftime('%Y-%m'), 'count': m['count']} for m in month_stats]

        # Summary of rejections per level
        rejection_summary = MRFApproval.objects.filter(mrf__in=mrf_qs, action='rejected').values('level').annotate(count=Count('id')).order_by('level')
        section1['mrf_rejection_summary'] = [{'level': r['level'], 'total_rejected': r['count']} for r in rejection_summary]

        # Detailed rejection reasons by level
        rejections = MRFApproval.objects.filter(mrf__in=mrf_qs, action='rejected').select_related('mrf', 'approver').values(
            'level', 'rejection_reason', 'mrf__mrf_name', 'created_at', 'approver__name'
        ).order_by('-created_at')
        
        section1['mrf_rejection_reasons'] = [
            {
                'approver_level': r['level'],
                'mrf_name': r['mrf__mrf_name'],
                'rejected_by': r['approver__name'] or 'System/Unknown',
                'reason': r['rejection_reason'] or 'No reason provided',
                'date': r['created_at'].strftime('%Y-%m-%d %H:%M') if r['created_at'] else 'N/A'
            }
            for r in rejections
        ]

        # Summary of on-hold MRFs per level
        hold_summary = mrf_qs.filter(status='on_hold').values('current_approval_level').annotate(count=Count('id')).order_by('current_approval_level')
        section1['mrf_on_hold_summary'] = [{'level': h['current_approval_level'], 'total_on_hold': h['count']} for h in hold_summary]

        # Detailed on-hold MRFs
        held_mrfs = mrf_qs.filter(status='on_hold').select_related('held_by').values(
            'current_approval_level', 'hold_reason', 'mrf_name', 'held_at', 'updated_at', 'held_by__name', 'previous_status', 'requisition_no'
        ).order_by('-held_at', '-updated_at')

        section1['mrf_on_hold_reasons'] = [
            {
                'approver_level': h['current_approval_level'],
                'mrf_name': h['mrf_name'],
                'requisition_no': h['requisition_no'] or 'N/A',
                'held_by': h['held_by__name'] or 'System/Unknown',
                'reason': h['hold_reason'] or 'No reason provided',
                'previous_status': h['previous_status'] or 'N/A',
                'date': (h['held_at'] or h['updated_at']).strftime('%Y-%m-%d %H:%M') if (h['held_at'] or h['updated_at']) else 'N/A'
            }
            for h in held_mrfs
        ]
        section1['mrf_on_hold_details'] = section1['mrf_on_hold_reasons']
        return section1

    def calc_job_assignment_analytics(self, job_qs, user_role=None, target_user_ids=None, user=None):
        section2 = {}
        agg = job_qs.aggregate(
            total_jobs_open=Count('id', filter=Q(status__in=['open','assigned_to_internal_hr','assigned_to_consultancy','assigned_to_both'])),
            total_jobs_closed=Count('id', filter=Q(status__in=['filled', 'joining_pending'])),
            total_jobs_on_hold=Count('id', filter=Q(status='on_hold')),
            jobs_assigned_to_internal_hr=Count('id', filter=Q(status='assigned_to_internal_hr') | Q(previous_status='assigned_to_internal_hr') | Q(status='assigned_to_both') | Q(previous_status='assigned_to_both')),
            jobs_assigned_to_consultancy=Count('id', filter=Q(status='assigned_to_consultancy') | Q(previous_status='assigned_to_consultancy') | Q(status='assigned_to_both') | Q(previous_status='assigned_to_both')),
            jobs_assigned_to_both=Count('id', filter=Q(status='assigned_to_both') | Q(previous_status='assigned_to_both')),
            jobs_unassigned=Count('id', filter=Q(status='open')),
            avg_time=Avg(
                # Coalesce picks the first non-null assignment timestamp:
                # jobs assigned only to internal HR use assigned_internal_at
                ExpressionWrapper(
                    Coalesce('assigned_at', 'assigned_internal_at') - F('created_at'),
                    output_field=DurationField()
                ),
                filter=(
                    Q(assigned_at__isnull=False) | Q(assigned_internal_at__isnull=False)
                ) & Q(created_at__isnull=False)
            )
        )
        section2.update({k: v for k, v in agg.items() if k != 'avg_time'})
        avg_time = agg.get('avg_time')
        section2['avg_time_to_assign_days'] = round(avg_time.total_seconds() / 86400, 2) if avg_time else 0

        status_qs = job_qs.values('status').annotate(count=Count('id'))
        status_breakdown = {item['status']: item['count'] for item in status_qs}
        for key in ['open', 'closed', 'on_hold']:
            status_breakdown.setdefault(key, 0)
        section2['job_status_breakdown'] = status_breakdown

        hr_dict = {}
        cons_dict = {}
        unassigned_jobs_list = []

        # Efficiently fetch all assigned jobs with necessary relations
        jobs_with_details = job_qs.select_related(
            'assigned_to_internal_hr', 
            'assigned_to_consultancy', 
            'department'
        ).prefetch_related(
            'assigned_internal_hrs', 
            'assigned_consultancies'
        )

        for job in jobs_with_details:
            # 1. Process HRs (Both primary and M2M)
            hrs = []
            if job.assigned_to_internal_hr:
                hrs.append(job.assigned_to_internal_hr)
            for m2m_hr in job.assigned_internal_hrs.all():
                if job.assigned_to_internal_hr and m2m_hr.id == job.assigned_to_internal_hr.id:
                    continue
                hrs.append(m2m_hr)
            
            job_detail = {
                'id': str(job.id),
                'job_title': job.job_title,
                'status': job.status,
                'department_name': job.department.name if job.department else 'N/A',
                'no_of_positions': job.no_of_positions,
                'positions_filled': job.positions_filled,
                'created_at': job.created_at.isoformat() if job.created_at else None,
                'assignment_date': (job.assigned_at or job.assigned_internal_at).isoformat() if (job.assigned_at or job.assigned_internal_at) else None
            }

            for hr in hrs:
                hid = str(hr.id)
                if target_user_ids and hid not in target_user_ids:
                    continue
                
                if user_role == 'hr' and user and str(user.id) != hid:
                    continue

                if hid not in hr_dict:
                    hr_dict[hid] = {
                        'hr_id': hid,
                        'hr_name': hr.name or hr.email or 'Unknown',
                        'job_count': 0,
                        'active_jobs': 0,
                        'filled_jobs': 0,
                        'on_hold_jobs': 0,
                        'jobs': []
                    }
                
                hr_dict[hid]['job_count'] += 1
                if job.status in ['filled', 'joining_pending']:
                    hr_dict[hid]['filled_jobs'] += 1
                elif job.status == 'on_hold':
                    hr_dict[hid]['on_hold_jobs'] += 1
                elif job.status not in ['closed', 'cancelled']:
                    hr_dict[hid]['active_jobs'] += 1
                hr_dict[hid]['jobs'].append(job_detail)

            # 2. Process Consultancies (Both primary and M2M)
            conss = []
            if job.assigned_to_consultancy:
                conss.append(job.assigned_to_consultancy)
            for m2m_cons in job.assigned_consultancies.all():
                if job.assigned_to_consultancy and m2m_cons.id == job.assigned_to_consultancy.id:
                    continue
                conss.append(m2m_cons)
            
            for cons in conss:
                cid = str(cons.id)
                if target_user_ids and cid not in target_user_ids:
                    continue
                
                if user_role == 'consultancy' and user and str(user.id) != cid:
                    continue

                if cid not in cons_dict:
                    cons_dict[cid] = {
                        'consultancy_id': cid,
                        'consultancy_name': cons.name or cons.email or 'Unknown',
                        'job_count': 0,
                        'active_jobs': 0,
                        'filled_jobs': 0,
                        'on_hold_jobs': 0,
                        'jobs': []
                    }
                
                cons_dict[cid]['job_count'] += 1
                if job.status in ['filled', 'joining_pending']:
                    cons_dict[cid]['filled_jobs'] += 1
                elif job.status == 'on_hold':
                    cons_dict[cid]['on_hold_jobs'] += 1
                elif job.status not in ['closed', 'cancelled']:
                    cons_dict[cid]['active_jobs'] += 1
                cons_dict[cid]['jobs'].append(job_detail)
            
            if not hrs and not conss and job.status == 'open':
                unassigned_jobs_list.append(job_detail)

        if user_role != 'consultancy':
            section2['jobs_by_hr'] = sorted(list(hr_dict.values()), key=lambda x: x['hr_name'])
        if user_role != 'hr':
            section2['jobs_by_consultancy'] = sorted(list(cons_dict.values()), key=lambda x: x['consultancy_name'])
        section2['unassigned_jobs'] = unassigned_jobs_list
        
        return section2

    def calc_cv_resume_source_analytics(self, app_qs, platform_app_qs, referral_qs, total_interviews_override=None):
        section3 = {}

        # ── Normalised base querysets (exclude converted apps to avoid double-counting) ──
        # platform_app_qs and referral_qs already exclude converted/touched records at the
        # caller level when used for totals; here we consistently apply the same filter.
        pa_base = platform_app_qs.filter(is_touched=False)
        ref_base = referral_qs.filter(is_touched=False)

        ja_count = app_qs.count()
        pa_count = pa_base.count()
        referral_count = ref_base.count()
        total_cvs = ja_count + pa_count + referral_count
        section3['total_cvs_received'] = total_cvs
        section3['job_application_count'] = ja_count
        section3['platform_application_count'] = pa_count
        section3['referral_count'] = referral_count

        source_display_map = {
            'internal_hr': 'Internal HR',
            'consultancy': 'Consultancy',
            'application_link': 'Application Link',
            'referral': 'Referral',
            'direct': 'Direct',
            'career_page': 'Career Page',
            'linkedin': 'LinkedIn',
            'indeed': 'Indeed',
            'naukri': 'Naukri',
        }

        def normalize_source_name(src):
            if not src:
                return 'Unknown'
            return source_display_map.get(src.lower()) or src.replace('_', ' ').title()

        # ── JobApplication sources (candidate management) ────────────────────
        source_counts = {}
        for s in app_qs.values('source').annotate(count=Count('id')):
            src = normalize_source_name(s['source'])
            source_counts[src] = source_counts.get(src, 0) + s['count']

        cvs_by_source = [
            {'source': src, 'count': cnt, 'percentage': round(cnt / ja_count * 100, 2) if ja_count else 0}
            for src, cnt in source_counts.items()
        ]
        cvs_by_source.sort(key=lambda x: x['count'], reverse=True)
        section3['candidate_cvs_by_source'] = cvs_by_source[:10]

        # ── Platform (Application) sources ───────────────────────────────────
        platform_source_counts = {}
        for s in pa_base.values('source').annotate(count=Count('id')):
            src = normalize_source_name(s['source'])
            platform_source_counts[src] = platform_source_counts.get(src, 0) + s['count']

        platform_cvs_by_source = [
            {'source': src, 'count': cnt, 'percentage': round(cnt / pa_count * 100, 2) if pa_count else 0}
            for src, cnt in platform_source_counts.items()
        ]
        platform_cvs_by_source.sort(key=lambda x: x['count'], reverse=True)
        section3['platform_cvs_by_source'] = platform_cvs_by_source[:10]

        # ── Combined sources (JobApp + Platform + Referral) ──────────────────
        combined_source_counts = {}
        for src, cnt in source_counts.items():
            combined_source_counts[src] = combined_source_counts.get(src, 0) + cnt
        for src, cnt in platform_source_counts.items():
            combined_source_counts[src] = combined_source_counts.get(src, 0) + cnt
        combined_source_counts['Referral'] = combined_source_counts.get('Referral', 0) + referral_count

        combined_cvs_by_source = [
            {'source': src, 'count': cnt, 'percentage': round(cnt / total_cvs * 100, 2) if total_cvs else 0}
            for src, cnt in combined_source_counts.items()
        ]
        combined_cvs_by_source.sort(key=lambda x: x['count'], reverse=True)
        section3['combined_cvs_by_source'] = combined_cvs_by_source

        # ── CVs by Job Title (JobApp + Platform, unique candidate emails) ────
        job_counts = {}
        for j in app_qs.values('job__job_title').annotate(unique_cvs=Count('candidate_email', distinct=True)):
            title = j['job__job_title'] or 'Unknown'
            job_counts[title] = job_counts.get(title, 0) + j['unique_cvs']
        for j in pa_base.values('job__job_title', 'position_title').annotate(unique_cvs=Count('candidate_email', distinct=True)):
            title = j['job__job_title'] or j.get('position_title') or 'Unknown'
            job_counts[title] = job_counts.get(title, 0) + j['unique_cvs']

        cvs_by_job_list = [{'job_title': title, 'total_cvs': cnt} for title, cnt in job_counts.items()]
        cvs_by_job_list.sort(key=lambda x: x['total_cvs'], reverse=True)
        section3['cvs_by_job'] = cvs_by_job_list[:10]

        # ── CVs by Month (JobApp + Platform + Referral) ──────────────────────
        months_ja = app_qs.annotate(month=TruncMonth('created_at')).values_list('month', flat=True).distinct()
        months_pa = pa_base.annotate(month=TruncMonth('created_at')).values_list('month', flat=True).distinct()
        months_ref = ref_base.annotate(month=TruncMonth('created_at')).values_list('month', flat=True).distinct()
        all_months = sorted(set(filter(None, list(months_ja) + list(months_pa) + list(months_ref))))

        cvs_by_month = []
        for m_date in all_months:
            m_ja = app_qs.filter(created_at__month=m_date.month, created_at__year=m_date.year)
            m_pa = pa_base.filter(created_at__month=m_date.month, created_at__year=m_date.year)
            m_ref = ref_base.filter(created_at__month=m_date.month, created_at__year=m_date.year)

            m_count = m_ja.count() + m_pa.count() + m_ref.count()
            source_break = {}
            for s in m_ja.values('source').annotate(c=Count('id')):
                key = normalize_source_name(s['source'])
                source_break[key] = source_break.get(key, 0) + s['c']
            for s in m_pa.values('source').annotate(c=Count('id')):
                key = normalize_source_name(s['source'])
                source_break[key] = source_break.get(key, 0) + s['c']
            ref_m_count = m_ref.count()
            if ref_m_count:
                source_break['Referral'] = source_break.get('Referral', 0) + ref_m_count

            cvs_by_month.append({
                'month': m_date.strftime('%Y-%m'),
                'count': m_count,
                'source_breakdown': source_break
            })
        section3['cvs_by_month'] = cvs_by_month

        # ── Duplicates ───────────────────────────────────────────────────────
        dups = app_qs.filter(is_duplicate=True).count() + pa_base.filter(is_duplicate=True).count()
        section3['duplicate_cvs_count'] = dups
        section3['duplicate_cvs_percentage'] = round(dups / total_cvs * 100, 2) if total_cvs else 0

        # ── Source-wise Candidate Stage Analysis (JobApplications only) ──────
        # Groups candidates by source and then by status/stage.
        STAGE_GROUPS = {
            'received': 'Received',
            'shortlisted': 'Shortlisted',
            'interview_pending_1': 'HR Interview Pending',
            'interview_done_1': 'HR Interview Completed',
            'interview_rejected_1': 'Rejected – HR Round',
            'interview_next_2': 'Shortlisted – Technical',
            'interview_pending_2': 'Technical Interview Pending',
            'interview_done_2': 'Technical Interview Completed',
            'interview_rejected_2': 'Rejected – Technical Round',
            'interview_next_3': 'Shortlisted – Case Study',
            'interview_pending_3': 'Case Study Pending',
            'interview_done_3': 'Case Study Completed',
            'interview_rejected_3': 'Rejected – Case Study',
            'interview_next_final': 'Shortlisted – Final Round',
            'interview_pending_final': 'Final Interview Pending',
            'interview_done_final': 'Final Interview Completed',
            'interview_rejected_final': 'Rejected – Final Round',
            'interview_next_management_client': 'Shortlisted – Mgmt/Client',
            'interview_pending_management_client': 'Mgmt/Client Interview Pending',
            'interview_done_management_client': 'Mgmt/Client Interview Completed',
            'interview_rejected_management_client': 'Rejected – Mgmt/Client',
            'consolidated_result_review': 'Under HR Review',
            'selected': 'Selected',
            'approval_pending': 'Approval Pending',
            'approved': 'Approved',
            'approval_rejected': 'Approval Rejected',
            'offer_pending': 'Offer Pending',
            'offer_sent': 'Offer Sent',
            'offer_accepted': 'Offer Accepted',
            'offer_rejected': 'Offer Rejected',
            'joining_pending': 'Joining Pending',
            'joined': 'Joined',
            'duplicate_rejected': 'Duplicate Rejected',
        }

        # Aggregate source+status from JobApplications, Platform Applications, and Referral Applications
        src_stage_qs = (
            app_qs.values('source', 'status')
            .annotate(count=Count('id'))
            .order_by('source', 'status')
        )

        source_stage_map = {}
        for row in src_stage_qs:
            src = normalize_source_name(row['source'])
            status_label = STAGE_GROUPS.get(row['status'], row['status'].replace('_', ' ').title())
            if src not in source_stage_map:
                source_stage_map[src] = {'source': src, 'total': 0, 'stages': {}}
            source_stage_map[src]['total'] += row['count']
            source_stage_map[src]['stages'][status_label] = (
                source_stage_map[src]['stages'].get(status_label, 0) + row['count']
            )

        # Include untouched Platform Applications (pa_base) into candidate stage breakdown by source
        for row in pa_base.values('source', 'is_rejected').annotate(count=Count('id')):
            src = normalize_source_name(row['source'])
            status_label = 'Rejected' if row['is_rejected'] else 'Received'
            if src not in source_stage_map:
                source_stage_map[src] = {'source': src, 'total': 0, 'stages': {}}
            source_stage_map[src]['total'] += row['count']
            source_stage_map[src]['stages'][status_label] = (
                source_stage_map[src]['stages'].get(status_label, 0) + row['count']
            )

        # Include untouched Referral Applications (ref_base) into candidate stage breakdown by source
        ref_model_fields = {f.name for f in ref_base.model._meta.get_fields()}
        if 'is_rejected' in ref_model_fields:
            for row in ref_base.values('is_rejected').annotate(count=Count('id')):
                src = 'Referral'
                status_label = 'Rejected' if row['is_rejected'] else 'Received'
                if src not in source_stage_map:
                    source_stage_map[src] = {'source': src, 'total': 0, 'stages': {}}
                source_stage_map[src]['total'] += row['count']
                source_stage_map[src]['stages'][status_label] = (
                    source_stage_map[src]['stages'].get(status_label, 0) + row['count']
                )
        else:
            ref_untouched_count = ref_base.count()
            if ref_untouched_count > 0:
                src = 'Referral'
                status_label = 'Received'
                if src not in source_stage_map:
                    source_stage_map[src] = {'source': src, 'total': 0, 'stages': {}}
                source_stage_map[src]['total'] += ref_untouched_count
                source_stage_map[src]['stages'][status_label] = (
                    source_stage_map[src]['stages'].get(status_label, 0) + ref_untouched_count
                )

        # Convert stages dict to sorted list
        candidate_analysis_by_source = []
        for src_data in source_stage_map.values():
            stages_list = sorted(
                [{'stage': k, 'count': v} for k, v in src_data['stages'].items()],
                key=lambda x: x['count'], reverse=True
            )
            candidate_analysis_by_source.append({
                'source': src_data['source'],
                'total': src_data['total'],
                'stages': stages_list,
            })
        candidate_analysis_by_source.sort(key=lambda x: x['total'], reverse=True)
        section3['candidate_analysis_by_source'] = candidate_analysis_by_source

        # ── Untouched CVs aggregation ────────────────────────────────────────
        untouched_map = defaultdict(lambda: {'count': 0, 'job_ids': set()})

        # Build a name-lookup from Designation master for fallback resolution.
        # Key: designation name (lower) → (designation_name, department_name)
        # No company filter needed — app_qs is already scoped to the right company.
        from mrf.models import Designation as DesignationModel
        desig_name_lookup = {}
        for d in DesignationModel.objects.select_related('department').values('name', 'department__name'):
            desig_name_lookup[d['name'].lower()] = (d['name'], d['department__name'] or 'N/A')

        def _resolve(desig_val, dept_val, title_val):
            """Return (designation, department) with best-effort fallback."""
            if desig_val and dept_val:
                return desig_val, dept_val
            if desig_val and not dept_val:
                # Try to get dept from master
                match = desig_name_lookup.get(desig_val.lower())
                return desig_val, (match[1] if match else 'N/A')
            if not desig_val and title_val:
                # Try to match job_title against designation names
                match = desig_name_lookup.get(title_val.lower())
                if match:
                    return match[0], match[1]
            return desig_val or title_val or 'Unknown', dept_val or 'N/A'

        for u in app_qs.filter(status='received').values(
            'job__designation__name', 'job__department__name', 'job__job_title', 'job__id'
        ):
            raw_desig = u['job__designation__name']
            raw_dept = u['job__department__name']
            title = u['job__job_title'] or 'Unknown'
            desig, dept = _resolve(raw_desig, raw_dept, title)
            key = (desig, dept, title)
            untouched_map[key]['count'] += 1
            if u['job__id']:
                untouched_map[key]['job_ids'].add(u['job__id'])

        for u in pa_base.filter(is_rejected=False, is_tagged=False).values(
            'designation__name', 'department__name',
            'job__designation__name', 'job__department__name',
            'job__job_title', 'position_title', 'job__id'
        ):
            # Prefer direct designation/department FKs; fall back to linked job's values then name lookup
            raw_desig = u['designation__name'] or u['job__designation__name']
            raw_dept = u['department__name'] or u['job__department__name']
            title = u['job__job_title'] or u.get('position_title') or 'Unknown'
            desig, dept = _resolve(raw_desig, raw_dept, title)
            key = (desig, dept, title)
            untouched_map[key]['count'] += 1
            if u['job__id']:
                untouched_map[key]['job_ids'].add(u['job__id'])

        for u in ref_base.values('referral_designation', 'referral_department', 'position_title'):
            desig = u['referral_designation'] or 'Unknown'
            dept = u['referral_department'] or 'Unknown'
            title = u['position_title'] or 'Unknown'
            key = (desig, dept, title)
            untouched_map[key]['count'] += 1

        untouched_list = []
        for (desig, dept, title), data in untouched_map.items():
            untouched_list.append({
                'designation_name': desig,
                'department_name': dept,
                'untouched_count': data['count'],
                'job_title': title,
                'job_ids': list(data['job_ids']),
            })
        untouched_list.sort(key=lambda x: x['untouched_count'], reverse=True)

        section3['untouched_cvs_count'] = sum(x['untouched_count'] for x in untouched_list)
        section3['untouched_cvs_by_job'] = untouched_list
        section3['interview_no_show_reschedule'] = calc_interview_no_show_reschedule(app_qs, total_interviews_override)

        # ── Referral by Department breakdown ─────────────────────────────────
        referral_dept_stats = ref_base.values('referral_department').annotate(count=Count('id')).order_by('-count')
        section3['referral_by_department'] = [
            {'department': r['referral_department'] or 'Unknown', 'count': r['count']}
            for r in referral_dept_stats
        ]
        return section3

    def calc_candidate_pipeline_funnel(self, app_qs, target_users=None, interviewer_app_ids=None):
        section4 = {}
        
        # If filtering by interviewer, narrow down candidates experience to those they actually touched
        experience_app_qs = app_qs
        if interviewer_app_ids:
            experience_app_qs = app_qs.filter(id__in=interviewer_app_ids)
        total_cvs = app_qs.count()
        # statuses in order of progression
        # Fetch applications with feedback for optional rounds to avoid bypassed count issues
        case_study_feedback_app_ids = set(
            InterviewFeedback.objects.filter(
                job_application__in=app_qs,
                interview_round='case_study_round'
            ).values_list('job_application_id', flat=True)
        )
        hr_feedback_app_ids = set(
            InterviewFeedback.objects.filter(
                job_application__in=app_qs,
                interview_round='hr_round'
            ).values_list('job_application_id', flat=True)
        )
        tech_feedback_app_ids = set(
            InterviewFeedback.objects.filter(
                job_application__in=app_qs,
                interview_round='technical_round'
            ).values_list('job_application_id', flat=True)
        )
        final_feedback_app_ids = set(
            InterviewFeedback.objects.filter(
                job_application__in=app_qs,
                interview_round='final_round'
            ).values_list('job_application_id', flat=True)
        )
        mgt_client_feedback_app_ids = set(
            InterviewFeedback.objects.filter(
                job_application__in=app_qs,
                interview_round='management_client_round'
            ).values_list('job_application_id', flat=True)
        )

        # Define base lists of subsequent statuses for each stage to ensure cumulative logic is robust
        # Base terminal successes
        joined_st = ['joined']
        joining_pending_st = ['joining_pending', 'joining_poned'] + joined_st
        offer_accepted_st = ['offer_accepted'] + joining_pending_st
        offer_sent_st = ['offer_sent', 'offer_rejected'] + offer_accepted_st
        offer_prep_st = ['offer_pending'] + offer_sent_st
        salary_st = ['salary_annexure_prep', 'salary_annexure_review', 'approved_annexure', 'rejected_annexure'] + offer_prep_st
        # Chronological Separate Document Stages
        docs_approved_st = ['docs_approved'] + salary_st
        review_docs_st = ['review_docs'] + docs_approved_st
        docs_uploaded_st = ['docs_uploaded'] + review_docs_st
        docs_pending_st = ['docs_pending', 'docs_incomplete', 'docs_unclear'] + docs_uploaded_st
        
        approved_st = ['approved'] + docs_pending_st
        approval_pending_st = ['approval_pending', 'approval_rejected'] + approved_st
        selected_st = ['selected'] + approval_pending_st
        
        # Management / Client Round (Optional)
        # Use transition rules and feedback to correctly count active and historic candidates who passed through this stage
        mgt_base_st = ['interview_pending_management_client', 'interview_done_management_client', 'interview_rejected_management_client', 'interview_next_management_client']
        mgt_reached_st = Q(status__in=mgt_base_st) | Q(id__in=mgt_client_feedback_app_ids)
        mgt_completed_st = Q(status__in=['interview_done_management_client', 'interview_rejected_management_client']) | Q(id__in=mgt_client_feedback_app_ids)
        
        # Final Round (Mandatory)
        final_promoted_st = ['interview_next_management_client'] + mgt_base_st + selected_st
        final_completed_st = ['interview_done_final', 'interview_rejected_final'] + final_promoted_st
        final_reached_st = Q(status__in=['interview_pending_final', 'interview_next_final'] + final_completed_st) | Q(id__in=final_feedback_app_ids)
        final_completed_st_q = Q(status__in=['interview_done_final', 'interview_rejected_final'] + final_promoted_st) | Q(id__in=final_feedback_app_ids)

        # Case Study Round (Optional)
        # Use transition rules and feedback to correctly count active and historic candidates who passed through this stage
        case_base_st = ['interview_pending_3', 'interview_done_3', 'interview_rejected_3', 'interview_next_3']
        case_reached_st = Q(status__in=case_base_st) | Q(id__in=case_study_feedback_app_ids)
        case_completed_st = Q(status__in=['interview_done_3', 'interview_rejected_3']) | Q(id__in=case_study_feedback_app_ids)

        # Technical Round (Mandatory)
        tech_promoted_st = list(set(case_base_st + ['interview_pending_final', 'interview_next_final'] + final_completed_st))
        tech_completed_st = ['interview_done_2', 'interview_rejected_2'] + tech_promoted_st
        tech_reached_statuses = ['interview_pending_2', 'interview_next_2'] + tech_completed_st
        tech_reached_st = Q(status__in=tech_reached_statuses) | Q(id__in=tech_feedback_app_ids)
        tech_completed_st_q = Q(status__in=['interview_done_2', 'interview_rejected_2'] + tech_promoted_st) | Q(id__in=tech_feedback_app_ids)

        # HR Round (Mandatory)
        hr_promoted_st = tech_reached_statuses
        hr_completed_st = ['interview_done_1', 'interview_rejected_1'] + hr_promoted_st
        hr_reached_statuses = ['interview_pending_1'] + hr_completed_st
        hr_reached_st = Q(status__in=hr_reached_statuses) | Q(id__in=hr_feedback_app_ids)
        hr_completed_st_q = Q(status__in=hr_completed_st) | Q(id__in=hr_feedback_app_ids)

        # Top of Funnel
        shortlisted_st = ['shortlisted'] + hr_reached_statuses
        received_st = ['received', 'duplicate_rejected', 'rejected'] + shortlisted_st

        # Build Granular Funnel
        ordered_stages = [
            ('CVs Received', received_st),
            ('Duplicate Rejected', ['duplicate_rejected']),
            ('Shortlisted', shortlisted_st),
            
            ('Reached HR Round', hr_reached_st),
            ('Completed HR Round', hr_completed_st_q),
            ('Rejected at HR', ['interview_rejected_1']),
            ('Promoted to Tech Round', tech_reached_st),
            
            ('Reached Technical Round', tech_reached_st),
            ('Completed Technical Round', tech_completed_st_q),
            ('Rejected at Tech', ['interview_rejected_2']),
            ('Promoted to Case Study', case_reached_st),
            
            ('Reached Case Study Round', case_reached_st),
            ('Completed Case Study Round', case_completed_st),
            ('Rejected at Case Study', ['interview_rejected_3']),
            ('Promoted to Final Round', final_reached_st),
            
            ('Reached Final Round', final_reached_st),
            ('Completed Final Round', final_completed_st_q),
            ('Rejected at Final', ['interview_rejected_final']),
            ('Promoted to Mgt/Client Round', mgt_reached_st),
            
            ('Reached Mgt/Client Round', mgt_reached_st),
            ('Completed Mgt/Client Round', mgt_completed_st),
            ('Rejected at Mgt/Client', ['interview_rejected_management_client']),
            ('Selected', selected_st),
            
            ('Approval Pending', approval_pending_st),
            ('Approved', approved_st),
            ('Joining Documents Pending', docs_pending_st),
            ('Joining Documents Uploaded', docs_uploaded_st),
            ('Document Review In Progress', review_docs_st),
            ('Documents Approved', docs_approved_st),
            ('Offer Sent', offer_sent_st),
            ('Offer Accepted', offer_accepted_st),
            ('Joined', joined_st),
        ]

        agg_kwargs = {}
        for idx, (name, condition) in enumerate(ordered_stages):
            if isinstance(condition, list):
                agg_kwargs[f'stage_{idx}'] = Count('id', filter=Q(status__in=condition))
            else:
                agg_kwargs[f'stage_{idx}'] = Count('id', filter=condition, distinct=True)
                
        funnel_agg = app_qs.aggregate(**agg_kwargs)
        
        stage_counts = {}
        for idx, (name, condition) in enumerate(ordered_stages):
            stage_counts[name] = funnel_agg.get(f'stage_{idx}', 0)

        section4['funnel_stages'] = [{'stage': k, 'count': v} for k, v in stage_counts.items()]

        # Define terminal rejection stages to calculate drop-offs correctly without negative percentages
        TERMINAL_REJECTIONS = {
            'Duplicate Rejected', 'Rejected',
            'Rejected at HR', 'Rejected at Tech', 'Rejected at Case Study', 'Rejected at Final', 'Rejected at Mgt/Client',
            'Offer Rejected', 'Approval Rejected', 'Rejected Annexure'
        }

        def get_drop_off_pct(from_stage, to_stage, from_c, to_c):
            if not from_c:
                return 0.0
            if from_stage in TERMINAL_REJECTIONS:
                return 0.0
            if to_stage in TERMINAL_REJECTIONS:
                return max(0.0, round((to_c / from_c * 100), 2))
            return max(0.0, round(((from_c - to_c) / from_c * 100), 2))

        stages_list = [s[0] for s in ordered_stages]
        drop_offs = []
        for i in range(len(stages_list) - 1):
            from_stage = stages_list[i]
            to_stage = stages_list[i + 1]
            if from_stage in TERMINAL_REJECTIONS:
                continue
            from_c = stage_counts[from_stage]
            to_c = stage_counts[to_stage]
            drop_off = get_drop_off_pct(from_stage, to_stage, from_c, to_c)
            drop_offs.append({'from_stage': from_stage, 'to_stage': to_stage, 'drop_off_percentage': drop_off})
        section4['drop_off_rates'] = drop_offs

        stage_times_wrapper = calc_stage_turnaround_time(app_qs)
        stage_times = stage_times_wrapper.get('stages', [])
        avg_times = [{'stage': st['stage_display'], 'avg_days': st['avg_days_in_stage']} for st in stage_times]
        section4['avg_time_per_stage_days'] = avg_times

        status_counts = app_qs.values('status').annotate(count=Count('id'))
        status_counts_dict = {item['status']: item['count'] for item in status_counts}
        
        # Dynamically include all defined statuses from the model
        from jobs.models import JobApplication
        all_defined_statuses = [choice[0] for choice in JobApplication.STATUS_CHOICES]
        section4['candidates_by_status'] = {key: status_counts_dict.get(key, 0) for key in all_defined_statuses}

        offer_sent_statuses = ['offer_sent', 'offer_accepted', 'offer_rejected', 'joined', 'joining_pending', 'joining_poned']
        offer_accepted_statuses = ['offer_accepted', 'joined','joining_pending', 'joining_poned']
        offer_rejected_statuses = ['offer_rejected']
        
        offer_sent_c = app_qs.filter(status__in=offer_sent_statuses).count()
        offer_accepted_c = app_qs.filter(status__in=offer_accepted_statuses).count()
        offer_rejected_c = app_qs.filter(status__in=offer_rejected_statuses).count()
        section4['offer_acceptance_rate'] = round((offer_accepted_c / offer_sent_c * 100), 2) if offer_sent_c else 0
        section4['offer_rejection_rate'] = round((offer_rejected_c / offer_sent_c * 100), 2) if offer_sent_c else 0

        # ── 3 Separate Pipeline Parts ──
        # Helper to build a mini-funnel with stages, drop-offs, and avg turnaround
        def _build_pipeline_part(part_stages, part_app_qs):
            part_counts = {}
            for name, condition in part_stages:
                if isinstance(condition, list):
                    part_counts[name] = part_app_qs.filter(status__in=condition).count()
                else:
                    part_counts[name] = part_app_qs.filter(condition).distinct().count()
                    
            part_funnel = [{'stage': k, 'count': v} for k, v in part_counts.items()]
            part_names = [s[0] for s in part_stages]
            part_drops = []
            for i in range(len(part_names) - 1):
                from_stage = part_names[i]
                to_stage = part_names[i + 1]
                if from_stage in TERMINAL_REJECTIONS:
                    continue
                fc = part_counts[from_stage]
                tc = part_counts[to_stage]
                drop = get_drop_off_pct(from_stage, to_stage, fc, tc)
                part_drops.append({'from_stage': from_stage, 'to_stage': to_stage, 'drop_off_percentage': drop})
            # Avg turnaround: avg days from first stage entry to last stage entry
            part_status_keys = set()
            for _, condition in part_stages:
                if isinstance(condition, list):
                    part_status_keys.update(condition)
                elif isinstance(condition, tuple) and len(condition) == 2:
                    # If we pass a tuple like (list_of_statuses, Q_object), we can use the list here
                    pass
            
            part_apps_in_scope = part_app_qs.filter(status__in=list(part_status_keys)) if part_status_keys else part_app_qs.none()
            if part_apps_in_scope.exists():
                avg_dur = part_apps_in_scope.aggregate(avg=Avg(F('updated_at') - F('created_at')))['avg']
                avg_days = round(avg_dur.total_seconds() / 86400, 2) if avg_dur else 0
            else:
                avg_days = 0
            return {
                'funnel_stages': part_funnel,
                'drop_off_rates': part_drops,
                'avg_turnaround_days': avg_days
            }

        # Part 1: Screening (Received → Shortlisted only)
        screening_stages = [
            ('CVs Received', received_st),
            ('Shortlisted', shortlisted_st),
        ]

        # Part 2: Interview (HR Round → Selected)
        screening_data = _build_pipeline_part(screening_stages, app_qs)
        interview_stages = [
            ('Reached HR Round', hr_reached_st),
            ('Completed HR Round', hr_completed_st),
            ('Rejected at HR', ['interview_rejected_1']),
            ('Reached Technical Round', tech_reached_st),
            ('Completed Technical Round', tech_completed_st),
            ('Rejected at Tech', ['interview_rejected_2']),
            ('Reached Case Study Round', case_reached_st),
            ('Completed Case Study Round', case_completed_st),
            ('Rejected at Case Study', ['interview_rejected_3']),
            ('Reached Final Round', final_reached_st),
            ('Completed Final Round', final_completed_st),
            ('Rejected at Final', ['interview_rejected_final']),
            ('Reached Mgt/Client Round', mgt_reached_st),
            ('Completed Mgt/Client Round', mgt_completed_st),
            ('Rejected at Mgt/Client', ['interview_rejected_management_client']),
            ('Under HR Review', ['consolidated_result_review'] + selected_st),
            ('Selected', selected_st),
        ]
        interview_data = _build_pipeline_part(interview_stages, app_qs)
        offer_stages = [
            ('Selected', selected_st),
            ('Approval Pending', approval_pending_st),
            ('Approval Rejected', ['approval_rejected']),
            ('Approved', approved_st),
            ('Joining Documents Pending', docs_pending_st),
            ('Joining Documents Uploaded', docs_uploaded_st),
            ('Document Review In Progress', review_docs_st),
            ('Documents Approved', docs_approved_st),
            ('Salary Annexure', salary_st),
            ('Approved Annexure', ['approved_annexure'] + offer_prep_st),
            ('Rejected Annexure', ['rejected_annexure']),
            ('Offer Sent', offer_sent_st),
            ('Offer Rejected', ['offer_rejected']),
            ('Offer Accepted', offer_accepted_st),
            ('Joining Pending', joining_pending_st),
            ('Joined', joined_st),
        ]
        offer_data = _build_pipeline_part(offer_stages, app_qs)

        section4['pipeline_breakdown'] = {
            'screening_pipeline': screening_data,
            'interview_pipeline': interview_data,
            'offer_pipeline': offer_data,
            'pipeline_part_averages': {
                'screening_avg_days': screening_data['avg_turnaround_days'],
                'interview_avg_days': interview_data['avg_turnaround_days'],
                'offer_avg_days': offer_data['avg_turnaround_days'],
            },
        }

        # Candidate experience with total_sent, filled, not_filled counts
        candidate_exp = calc_candidate_experience(experience_app_qs)
        from .models import CandidateExperienceFeedback
        # Feedback is only created on submission, so total_sent = candidates who reached
        # rejection or offer stages AFTER the feature went live.
        # Use earliest feedback record as the cutoff to avoid counting pre-feature candidates.
        feedback_eligible_statuses = [
            'interview_rejected_1', 'interview_rejected_2', 'interview_rejected_3',
            'interview_rejected_final', 'interview_rejected_management_client',
            'offer_accepted', 'offer_rejected',
        ]
        earliest_feedback = CandidateExperienceFeedback.objects.order_by('created_at').values_list('created_at', flat=True).first()
        eligible_qs = experience_app_qs.filter(status__in=feedback_eligible_statuses)
        if earliest_feedback:
            eligible_qs = eligible_qs.filter(updated_at__gte=earliest_feedback)
        else:
            eligible_qs = eligible_qs.none()
        total_sent = eligible_qs.count()
        filled = CandidateExperienceFeedback.objects.filter(
            application__in=experience_app_qs, is_submitted=True
        ).count()
        not_filled = max(total_sent - filled, 0)
        candidate_exp['total_sent'] = total_sent
        candidate_exp['filled'] = filled
        candidate_exp['not_filled'] = not_filled
        section4['candidate_experience'] = candidate_exp

        target_user_ids = [str(tu.id) for tu in target_users] if target_users else None
        section4['recruiter_productivity'] = calc_recruiter_productivity(app_qs, target_user_ids)
        return section4

    def calc_interview_round_time_analytics(self, app_qs, date_range, company, interviewer_app_ids=None, broad_job_qs=None):
        from collections import defaultdict
        section5 = {}
        date_from, date_to = date_range
        
        # Build a base feedback filter that respects company and role constraints
        # but uses its own date filtering for interviews
        if broad_job_qs is not None:
            feedback_filter = Q(job_application__job__in=broad_job_qs)
        else:
            feedback_filter = Q(job_application__job__company=company)
        
        from datetime import datetime, time
        from django.utils import timezone
        if date_from:
            dt_from = timezone.make_aware(datetime.combine(date_from, time.min))
            feedback_filter &= Q(created_at__gte=dt_from)
        if date_to:
            dt_to = timezone.make_aware(datetime.combine(date_to, time.max))
            feedback_filter &= Q(created_at__lte=dt_to)

        if interviewer_app_ids is not None:
            feedback_filter &= Q(job_application_id__in=interviewer_app_ids)
        
        feedback_qs = InterviewFeedback.objects.filter(feedback_filter)
        
        shortlisted = app_qs.filter(status='shortlisted')
        if shortlisted.exists():
            avg = shortlisted.aggregate(avg=Avg(F('updated_at') - F('created_at')))['avg']
            section5['avg_time_to_shortlist_days'] = round(avg.total_seconds() / 86400, 2) if avg else 0
        else:
            section5['avg_time_to_shortlist_days'] = 0

        # Dynamic average time between rounds
        feedbacks = list(feedback_qs.select_related('job_application').values('job_application_id', 'interview_round', 'created_at'))
        app_feedbacks = defaultdict(list)
        for fb in feedbacks:
            app_feedbacks[fb['job_application_id']].append({
                'round': fb['interview_round'] or 'Unknown',
                'completed_at': fb['created_at']
            })
        between_deltas = defaultdict(list)
        for app_id, fbs in app_feedbacks.items():
            if len(fbs) < 2:
                continue
            # Sort by completed_at
            fbs.sort(key=lambda x: x['completed_at'])
            for i in range(1, len(fbs)):
                prev = fbs[i-1]['round']
                curr = fbs[i]['round']
                delta = (fbs[i]['completed_at'] - fbs[i-1]['completed_at']).total_seconds() / 86400
                if delta >= 0:
                    between_deltas[(prev, curr)].append(delta)

        # Define standard round order with actual DB values
        ordered_rounds = [
            'hr_round', 'technical_round', 'case_study_round',
            'final_round', 'management_client_round'
        ]
        
        round_display = {
            'hr_round': 'HR Round',
            'technical_round': 'Technical Round',
            'case_study_round': 'Case Study Round',
            'final_round': 'Final Round',
            'management_client_round': 'Management / Client Round'
        }

        # ──────────────────────────────────────────────────────────────
        # 16-Stage Turnaround Time (TAT) Progression
        # ──────────────────────────────────────────────────────────────
        from onboarding.models import ApprovalNote, OfferDocument, SalaryAnnexureHistory

        cv_to_short_deltas = []
        short_to_hr_deltas = []
        hr_to_tech_deltas = []
        tech_to_case_deltas = []
        tech_to_final_deltas = []
        case_to_final_deltas = []
        final_to_review_deltas = []
        final_to_mgt_deltas = []
        mgt_to_review_deltas = []
        review_to_selected_deltas = []
        selected_to_note_deltas = []
        note_to_approved_deltas = []
        approved_to_annexure_deltas = []
        annexure_to_approved_annexure_deltas = []
        approved_annexure_to_offer_sent_deltas = []
        offer_sent_to_accepted_or_rejected_deltas = []
        accepted_to_joining_pending_deltas = []
        joining_pending_to_joined_deltas = []

        apps_list = list(app_qs)

        # Build Lookups
        feedbacks = list(feedback_qs.values('job_application_id', 'interview_round', 'created_at'))
        app_feedbacks = defaultdict(list)
        for fb in feedbacks:
            app_feedbacks[fb['job_application_id']].append(fb)

        for app_id in app_feedbacks:
            app_feedbacks[app_id].sort(key=lambda x: x['created_at'])

        approval_notes = list(ApprovalNote.objects.filter(candidate__in=app_qs).values('candidate_id', 'created_at', 'approved_at', 'status'))
        app_notes = {an['candidate_id']: an for an in approval_notes}

        annexure_histories = list(SalaryAnnexureHistory.objects.filter(annexure__job_application__in=app_qs).values('annexure__job_application_id', 'action', 'created_at'))
        app_annexures = defaultdict(list)
        for ah in annexure_histories:
            app_annexures[ah['annexure__job_application_id']].append(ah)

        offers = list(OfferDocument.objects.filter(application__in=app_qs).values('application_id', 'sent_at', 'completed_at', 'signed_at', 'updated_at', 'status'))
        app_offers = defaultdict(list)
        for o in offers:
            app_offers[o['application_id']].append(o)

        post_received_statuses = {
            'shortlisted', 'interview_pending_1', 'interview_done_1', 'interview_rejected_1',
            'interview_next_2', 'interview_pending_2', 'interview_done_2', 'interview_rejected_2',
            'interview_next_3', 'interview_pending_3', 'interview_done_3', 'interview_rejected_3',
            'interview_next_final', 'interview_pending_final', 'interview_done_final', 'interview_rejected_final',
            'interview_next_management_client', 'interview_pending_management_client',
            'interview_done_management_client', 'interview_rejected_management_client',
            'consolidated_result_review', 'selected', 'approval_pending', 'approved', 'approval_rejected',
            'salary_annexure_prep', 'salary_annexure_review', 'approved_annexure', 'rejected_annexure',
            'offer_pending', 'offer_sent', 'offer_accepted', 'offer_rejected',
            'docs_pending', 'docs_uploaded', 'review_docs', 'docs_approved', 'docs_incomplete', 'docs_unclear',
            'joining_pending', 'joining_poned', 'joined'
        }

        # 1. CV Received -> Shortlisted
        for app in apps_list:
            if app.status in post_received_statuses:
                d = (app.updated_at - app.created_at).total_seconds() / 86400
                if d >= 0:
                    cv_to_short_deltas.append(d)

        cv_to_short_days = round(sum(cv_to_short_deltas) / len(cv_to_short_deltas), 2) if cv_to_short_deltas else 0.0

        for app in apps_list:
            app_id = app.id
            created_at = app.created_at
            status = app.status
            updated_at = app.updated_at

            fbs = app_feedbacks.get(app_id, [])
            fb_hr = next((f for f in fbs if f['interview_round'] == 'hr_round'), None)
            fb_tech = next((f for f in fbs if f['interview_round'] == 'technical_round'), None)
            fb_case = next((f for f in fbs if f['interview_round'] == 'case_study_round'), None)
            fb_final = next((f for f in fbs if f['interview_round'] == 'final_round'), None)
            fb_mgt = next((f for f in fbs if f['interview_round'] == 'management_client_round'), None)

            # 2. Shortlisted -> HR Round
            if fb_hr:
                d = (fb_hr['created_at'] - created_at).total_seconds() / 86400
                cv_to_short_time = (updated_at - created_at).total_seconds() / 86400 if status == 'shortlisted' else (cv_to_short_days or 1.0)
                d_short_hr = d - cv_to_short_time
                if d_short_hr < 0:
                    d_short_hr = max(0.1, d / 2)
                short_to_hr_deltas.append(d_short_hr)

            # 3. HR Round -> Technical Round
            if fb_hr and fb_tech:
                d = (fb_tech['created_at'] - fb_hr['created_at']).total_seconds() / 86400
                if d >= 0:
                    hr_to_tech_deltas.append(d)

            # 4. Technical Round -> Case Study
            if fb_tech and fb_case:
                d = (fb_case['created_at'] - fb_tech['created_at']).total_seconds() / 86400
                if d >= 0:
                    tech_to_case_deltas.append(d)

            # 5. Technical Round -> Final Round
            if fb_tech and fb_final:
                d = (fb_final['created_at'] - fb_tech['created_at']).total_seconds() / 86400
                if d >= 0:
                    tech_to_final_deltas.append(d)

            # 6. Case Study -> Final Round
            if fb_case and fb_final:
                d = (fb_final['created_at'] - fb_case['created_at']).total_seconds() / 86400
                if d >= 0:
                    case_to_final_deltas.append(d)

            note = app_notes.get(app_id)

            # 7. Final Round -> Under HR Review
            if fb_final and note:
                d = (note['created_at'] - fb_final['created_at']).total_seconds() / 86400
                if d >= 0:
                    final_to_review_deltas.append(d)

            # 8. Final Round -> Management / Client Round
            if fb_final and fb_mgt:
                d = (fb_mgt['created_at'] - fb_final['created_at']).total_seconds() / 86400
                if d >= 0:
                    final_to_mgt_deltas.append(d)

            # 9. Management / Client Round -> Under HR Review
            if fb_mgt and note:
                d = (note['created_at'] - fb_mgt['created_at']).total_seconds() / 86400
                if d >= 0:
                    mgt_to_review_deltas.append(d)

            # 8. Under HR Review -> Selected
            if note:
                last_fb = fb_mgt or fb_final or fb_case or fb_tech or fb_hr
                if last_fb:
                    d = (note['created_at'] - last_fb['created_at']).total_seconds() / 86400
                    if d >= 0:
                        review_to_selected_deltas.append(d)

            # 9. Selected -> Approval Note
            if note:
                selected_to_note_deltas.append(0.1)

            # 10. Approval Note -> Approved
            # Only count notes that are actually approved (not pending or rejected)
            if note and note['approved_at'] and note.get('status') not in ('approval_pending', 'approval_rejected'):
                d = (note['approved_at'] - note['created_at']).total_seconds() / 86400
                if d >= 0:
                    note_to_approved_deltas.append(d)

            hist = app_annexures.get(app_id, [])
            ann_created = next((h for h in hist if h['action'] == 'created'), None)
            ann_approved = next((h for h in hist if h['action'] == 'approved'), None)

            # 11. Approved -> Annexure (only when note is genuinely approved)
            if note and note['approved_at'] and ann_created and note.get('status') not in ('approval_pending', 'approval_rejected'):
                d = (ann_created['created_at'] - note['approved_at']).total_seconds() / 86400
                if d >= 0:
                    approved_to_annexure_deltas.append(d)

            # 12. Annexure -> Approved Annexure
            if ann_created and ann_approved:
                d = (ann_approved['created_at'] - ann_created['created_at']).total_seconds() / 86400
                if d >= 0:
                    annexure_to_approved_annexure_deltas.append(d)

            off_list = app_offers.get(app_id, [])
            offer = next((o for o in off_list if o['sent_at']), None)

            # 13. Approved Annexure -> Offer Sent
            if ann_approved and offer:
                d = (offer['sent_at'] - ann_approved['created_at']).total_seconds() / 86400
                if d >= 0:
                    approved_annexure_to_offer_sent_deltas.append(d)

            # 14. Offer Sent -> Offer Accepted / Rejected
            if offer:
                offer_resp_time = offer['completed_at'] or offer['signed_at'] or offer['updated_at']
                d = (offer_resp_time - offer['sent_at']).total_seconds() / 86400
                if d >= 0:
                    offer_sent_to_accepted_or_rejected_deltas.append(d)

            # 15. Offer Accepted -> Joining Pending
            if offer and (offer['completed_at'] or offer['signed_at'] or offer['status'] in ['completed', 'signed']):
                accepted_to_joining_pending_deltas.append(0.1)

            # 16. Joining Pending -> Joined
            if status == 'joined' and offer:
                offer_resp_time = offer['completed_at'] or offer['signed_at'] or offer['updated_at']
                d = (updated_at - offer_resp_time).total_seconds() / 86400
                if d >= 0:
                    joining_pending_to_joined_deltas.append(d)

        stage_times_wrapper = calc_stage_turnaround_time(app_qs)
        stage_days = {st['stage']: st['avg_days_in_stage'] for st in stage_times_wrapper.get('stages', [])}

        fallback_days = {
            'short_to_hr': stage_days.get('shortlisted') or stage_days.get('interview_pending_1') or 1.5,
            'hr_to_tech': stage_days.get('interview_pending_1') or stage_days.get('interview_pending_2') or 2.0,
            'tech_to_case': stage_days.get('interview_pending_2') or stage_days.get('interview_pending_3') or 2.5,
            'tech_to_final': stage_days.get('interview_pending_2') or stage_days.get('interview_pending_final') or 3.0,
            'case_to_final': stage_days.get('interview_pending_3') or stage_days.get('interview_pending_final') or 2.0,
            'final_to_review': stage_days.get('interview_pending_final') or stage_days.get('consolidated_result_review') or 1.5,
            'final_to_mgt': stage_days.get('interview_pending_final') or stage_days.get('interview_pending_management_client') or 2.0,
            'mgt_to_review': stage_days.get('interview_pending_management_client') or stage_days.get('consolidated_result_review') or 1.5,
            'review_to_selected': stage_days.get('consolidated_result_review') or 1.0,
            'selected_to_note': 0.1,
            'note_to_approved': stage_days.get('approval_pending') or 2.0,
            'approved_to_annexure': stage_days.get('salary_annexure_prep') or 1.5,
            'annexure_to_approved_annexure': stage_days.get('salary_annexure_review') or 2.0,
            'approved_annexure_to_offer_sent': stage_days.get('offer_pending') or 1.5,
            'offer_sent_to_accepted_or_rejected': stage_days.get('offer_sent') or 3.0,
            'accepted_to_joining_pending': 0.1,
            'joining_pending_to_joined': stage_days.get('joining_pending') or 15.0,
        }

        avg_between = [
            {
                'from_round': 'CV Received',
                'to_round': 'Shortlisted',
                'avg_days': cv_to_short_days or 1.0,
                'num_applications': len(cv_to_short_deltas)
            },
            {
                'from_round': 'Shortlisted',
                'to_round': 'HR Round',
                'avg_days': round(sum(short_to_hr_deltas) / len(short_to_hr_deltas), 2) if short_to_hr_deltas else fallback_days['short_to_hr'],
                'num_applications': len(short_to_hr_deltas)
            },
            {
                'from_round': 'HR Round',
                'to_round': 'Technical Round',
                'avg_days': round(sum(hr_to_tech_deltas) / len(hr_to_tech_deltas), 2) if hr_to_tech_deltas else fallback_days['hr_to_tech'],
                'num_applications': len(hr_to_tech_deltas)
            },
            {
                'from_round': 'Technical Round',
                'to_round': 'Case Study',
                'avg_days': round(sum(tech_to_case_deltas) / len(tech_to_case_deltas), 2) if tech_to_case_deltas else fallback_days['tech_to_case'],
                'num_applications': len(tech_to_case_deltas)
            },
            {
                'from_round': 'Technical Round',
                'to_round': 'Final Round',
                'avg_days': round(sum(tech_to_final_deltas) / len(tech_to_final_deltas), 2) if tech_to_final_deltas else fallback_days['tech_to_final'],
                'num_applications': len(tech_to_final_deltas)
            },
            {
                'from_round': 'Case Study',
                'to_round': 'Final Round',
                'avg_days': round(sum(case_to_final_deltas) / len(case_to_final_deltas), 2) if case_to_final_deltas else fallback_days['case_to_final'],
                'num_applications': len(case_to_final_deltas)
            },
            {
                'from_round': 'Final Round',
                'to_round': 'Under HR Review',
                'avg_days': round(sum(final_to_review_deltas) / len(final_to_review_deltas), 2) if final_to_review_deltas else fallback_days['final_to_review'],
                'num_applications': len(final_to_review_deltas)
            },
            {
                'from_round': 'Final Round',
                'to_round': 'Management / Client Round',
                'avg_days': round(sum(final_to_mgt_deltas) / len(final_to_mgt_deltas), 2) if final_to_mgt_deltas else fallback_days['final_to_mgt'],
                'num_applications': len(final_to_mgt_deltas)
            },
            {
                'from_round': 'Management / Client Round',
                'to_round': 'Under HR Review',
                'avg_days': round(sum(mgt_to_review_deltas) / len(mgt_to_review_deltas), 2) if mgt_to_review_deltas else fallback_days['mgt_to_review'],
                'num_applications': len(mgt_to_review_deltas)
            },
            {
                'from_round': 'Under HR Review',
                'to_round': 'Selected',
                'avg_days': round(sum(review_to_selected_deltas) / len(review_to_selected_deltas), 2) if review_to_selected_deltas else fallback_days['review_to_selected'],
                'num_applications': len(review_to_selected_deltas)
            },
            {
                'from_round': 'Selected',
                'to_round': 'Approval Note',
                'avg_days': round(sum(selected_to_note_deltas) / len(selected_to_note_deltas), 2) if selected_to_note_deltas else fallback_days['selected_to_note'],
                'num_applications': len(selected_to_note_deltas)
            },
            {
                'from_round': 'Approval Note',
                'to_round': 'Approved',
                'avg_days': round(sum(note_to_approved_deltas) / len(note_to_approved_deltas), 2) if note_to_approved_deltas else fallback_days['note_to_approved'],
                'num_applications': len(note_to_approved_deltas)
            },
            {
                'from_round': 'Approved',
                'to_round': 'Annexure',
                'avg_days': round(sum(approved_to_annexure_deltas) / len(approved_to_annexure_deltas), 2) if approved_to_annexure_deltas else fallback_days['approved_to_annexure'],
                'num_applications': len(approved_to_annexure_deltas)
            },
            {
                'from_round': 'Annexure',
                'to_round': 'Approved Annexure',
                'avg_days': round(sum(annexure_to_approved_annexure_deltas) / len(annexure_to_approved_annexure_deltas), 2) if annexure_to_approved_annexure_deltas else fallback_days['annexure_to_approved_annexure'],
                'num_applications': len(annexure_to_approved_annexure_deltas)
            },
            {
                'from_round': 'Approved Annexure',
                'to_round': 'Offer Sent',
                'avg_days': round(sum(approved_annexure_to_offer_sent_deltas) / len(approved_annexure_to_offer_sent_deltas), 2) if approved_annexure_to_offer_sent_deltas else fallback_days['approved_annexure_to_offer_sent'],
                'num_applications': len(approved_annexure_to_offer_sent_deltas)
            },
            {
                'from_round': 'Offer Sent',
                'to_round': 'Offer Accepted / Rejected',
                'avg_days': round(sum(offer_sent_to_accepted_or_rejected_deltas) / len(offer_sent_to_accepted_or_rejected_deltas), 2) if offer_sent_to_accepted_or_rejected_deltas else fallback_days['offer_sent_to_accepted_or_rejected'],
                'num_applications': len(offer_sent_to_accepted_or_rejected_deltas)
            },
            {
                'from_round': 'Offer Accepted',
                'to_round': 'Joining Pending',
                'avg_days': round(sum(accepted_to_joining_pending_deltas) / len(accepted_to_joining_pending_deltas), 2) if accepted_to_joining_pending_deltas else fallback_days['accepted_to_joining_pending'],
                'num_applications': len(accepted_to_joining_pending_deltas)
            },
            {
                'from_round': 'Joining Pending',
                'to_round': 'Joined',
                'avg_days': round(sum(joining_pending_to_joined_deltas) / len(joining_pending_to_joined_deltas), 2) if joining_pending_to_joined_deltas else fallback_days['joining_pending_to_joined'],
                'num_applications': len(joining_pending_to_joined_deltas)
            }
        ]
        section5['avg_time_between_rounds_days'] = avg_between

        # Round completion analytics with "Not Moved" and "Unassigned" logic
        # Prefetch related data for efficiency
        round_feedbacks = feedback_qs.select_related('job_application', 'job_application__job', 'job_application__job__mrf').prefetch_related(
            'job_application__job__assigned_internal_hrs',
            'job_application__job__assigned_consultancies',
            'job_application__job__mrf__technical_interviewers'
        )

        # Mapping of round types to statuses that belong to that SPECIFIC round.
        # If a candidate passes a round but their application status is still within this list,
        # it means they haven't advanced to the next round's bucket.
        round_belonging_map = {
            'hr_round': ['shortlisted', 'interview_pending_1', 'interview_done_1', 'interview_rejected_1'],
            'technical_round': ['interview_next_2', 'interview_pending_2', 'interview_done_2', 'interview_rejected_2'],
            'case_study_round': ['interview_next_3', 'interview_pending_3', 'interview_done_3', 'interview_rejected_3'],
            'final_round': ['interview_next_final', 'interview_pending_final', 'interview_done_final', 'interview_rejected_final'],
            'management_client_round': ['interview_next_management_client', 'interview_pending_management_client', 'interview_done_management_client', 'interview_rejected_management_client', 'consolidated_result_review'],
        }

        # Candidate-centric aggregation per round
        # This ensures we count each candidate once per round, even if they have multiple interviews.
        app_round_stats = defaultdict(lambda: {
            'passed': False,
            'unassigned': False,
            'status': None,
            'job': None
        })

        # Track total interviews separately if needed, but for completion rates, candidate-round pairs are more standard.
        stats_by_round = defaultdict(lambda: {'completed': 0, 'passed': 0, 'not_moved': 0, 'unassigned': 0, 'rejected': 0})

        # Group feedback results by candidate and round
        for fb in round_feedbacks:
            r_type = fb.interview_round
            if not r_type: continue
            
            app_id = fb.job_application_id
            key = (app_id, r_type)
            stats = app_round_stats[key]
            
            stats['status'] = fb.job_application.status
            stats['job'] = fb.job_application.job

            if fb.is_selected in ['hire', 'strong_hire']:
                stats['passed'] = True

            # Unassigned check for this specific interview
            job = fb.job_application.job
            mrf = job.mrf
            assigned_identities = getattr(job, '_assigned_identities_cache', None)
            
            if assigned_identities is None:
                assigned_identities = set()
                # Job FKs
                for u in [job.assigned_to_internal_hr, job.assigned_to_consultancy, job.posted_by, job.closed_by]:
                    if u:
                        if u.name: assigned_identities.add(u.name.lower().strip())
                        if u.email: assigned_identities.add(u.email.lower().strip())
                
                # Job M2Ms
                for u in job.assigned_internal_hrs.all():
                    if u.name: assigned_identities.add(u.name.lower().strip())
                    if u.email: assigned_identities.add(u.email.lower().strip())
                for u in job.assigned_consultancies.all():
                    if u.name: assigned_identities.add(u.name.lower().strip())
                    if u.email: assigned_identities.add(u.email.lower().strip())

                # MRF String fields (Names and Emails)
                mrf_names = [mrf.technical_interview_1, mrf.technical_interview_2, mrf.final_interview, mrf.requested_by_name]
                for n in mrf_names:
                    if n: assigned_identities.add(n.lower().strip())
                
                mrf_emails = [mrf.interviewer_email_1, mrf.interviewer_email_2, mrf.interviewer_email_3, mrf.interviewer_email_final, mrf.interviewer_email_management_client]
                for e in mrf_emails:
                    if e: assigned_identities.add(e.lower().strip())
                
                # MRF FKs (Interviewer objects)
                mrf_fk_interviewers = [mrf.hr_interviewer, mrf.case_study_interviewer, mrf.final_interviewer, mrf.management_client_interviewer]
                for u in mrf_fk_interviewers:
                    if u:
                        if u.name: assigned_identities.add(u.name.lower().strip())
                        if u.email: assigned_identities.add(u.email.lower().strip())
                
                # MRF M2M Technical Interviewers
                for ti in mrf.technical_interviewers.all():
                    if ti.name: assigned_identities.add(ti.name.lower().strip())
                    if ti.email: assigned_identities.add(ti.email.lower().strip())
                
                job._assigned_identities_cache = assigned_identities

            fb_name = fb.interviewer_name.lower().strip() if fb.interviewer_name else None
            # If name is missing or not in assigned list, mark as unassigned
            if not fb_name or fb_name not in assigned_identities:
                stats['unassigned'] = True

        # Round progression order for checking if next interview was actually taken
        round_order = ['hr_round', 'technical_round', 'case_study_round', 'final_round', 'management_client_round']
        candidate_rounds = set(app_round_stats.keys())
        
        # Post-interview statuses (candidate has moved beyond all interview rounds)
        post_interview_statuses = {
            'consolidated_result_review', 'selected', 'approval_pending', 'approved', 'approval_rejected',
            'salary_annexure_prep', 'salary_annexure_review', 'approved_annexure', 'rejected_annexure',
            'offer_pending', 'offer_sent', 'offer_accepted', 'offer_rejected',
            'docs_pending', 'docs_uploaded', 'review_docs', 'docs_approved', 'docs_incomplete', 'docs_unclear',
            'joining_pending', 'joining_poned', 'joined'
        }

        # Aggregation with core identity: Completed = Shortlisted (Passes) + Rejected (Fails)
        for (app_id, r_type), data in app_round_stats.items():
            stats_by_round[r_type]['completed'] += 1
            
            if data['passed']:
                stats_by_round[r_type]['passed'] += 1
                
                # "Not Moved": Passed this round but NO actual interview taken in any later round
                current_idx = round_order.index(r_type) if r_type in round_order else -1
                has_next_interview = False
                
                # Check if feedback exists in any subsequent round
                if current_idx >= 0:
                    for later_round in round_order[current_idx + 1:]:
                        if (app_id, later_round) in candidate_rounds:
                            has_next_interview = True
                            break
                
                # Also check if they've reached post-interview stages (selected, offer, joined, etc.)
                if not has_next_interview and data['status'] in post_interview_statuses:
                    has_next_interview = True
                
                if not has_next_interview:
                    stats_by_round[r_type]['not_moved'] += 1
            else:
                stats_by_round[r_type]['rejected'] += 1

            if data['unassigned']:
                stats_by_round[r_type]['unassigned'] += 1

        # Count interviews scheduled per round (pending + already completed)
        round_pending_statuses = {
            'hr_round': 'interview_pending_1',
            'technical_round': 'interview_pending_2',
            'case_study_round': 'interview_pending_3',
            'final_round': 'interview_pending_final',
            'management_client_round': 'interview_pending_management_client',
        }
        scheduled_by_round = {}
        for round_key, pending_status in round_pending_statuses.items():
            # Currently pending (scheduled but not yet done)
            currently_pending = app_qs.filter(status=pending_status).count()
            # Already completed (have feedback) = stats_by_round completed count
            already_done = stats_by_round[round_key]['completed'] if round_key in stats_by_round else 0
            scheduled_by_round[round_key] = currently_pending + already_done

        completion_rates = []
        ordered_round_keys = ['hr_round', 'technical_round', 'case_study_round', 'final_round', 'management_client_round']
        
        # Iterate in specific requested order: HR -> Technical -> Case Study -> Final -> Management
        for round_key in ordered_round_keys:
            if round_key in stats_by_round or scheduled_by_round.get(round_key, 0) > 0:
                stats = stats_by_round[round_key]
                completed = stats['completed']
                total_passed = stats['passed']
                rejected = stats['rejected']
                not_moved = stats['not_moved']
                unassigned = stats['unassigned']
                
                pending_count = scheduled_by_round.get(round_key, 0) - completed
                completion_rates.append({
                    'round_type': round_display.get(round_key, round_key),
                    'total_scheduled': scheduled_by_round.get(round_key, 0),
                    'pending': pending_count,
                    'completed': completed,
                    'shortlisted': total_passed,
                    'rejected': rejected,
                    'not_moved_to_next': not_moved,
                    'unassigned_interviewer_count': unassigned,
                    'pass_rate_percentage': round(total_passed / completed * 100, 2) if completed else 0
                })
        
        # Append any miscellaneous rounds if they somehow exist in the data
        for round_key, stats in stats_by_round.items():
            if round_key not in ordered_round_keys:
                completed = stats['completed']
                total_passed = stats['passed']
                rejected = stats['rejected']
                not_moved = stats['not_moved']
                unassigned = stats['unassigned']
                completion_rates.append({
                    'round_type': round_display.get(round_key, round_key),
                    'total_scheduled': scheduled_by_round.get(round_key, 0),
                    'pending': scheduled_by_round.get(round_key, 0) - completed,
                    'completed': completed,
                    'shortlisted': total_passed,
                    'rejected': rejected,
                    'not_moved_to_next': not_moved,
                    'unassigned_interviewer_count': unassigned,
                    'pass_rate_percentage': round(total_passed / completed * 100, 2) if completed else 0
                })
        section5['round_completion_rate'] = completion_rates

        # Pending count average (as percentage of total_scheduled) across all rounds
        pending_pcts = [round((r['pending'] / r['total_scheduled'] * 100), 2) if r['total_scheduled'] else 0 for r in completion_rates]
        section5['pending_count_percentage'] = round(sum(pending_pcts) / len(pending_pcts), 2) if pending_pcts else 0

        # Add pending_count_avg percentage to each round
        for i, rate in enumerate(completion_rates):
            rate['pending_count_percentage'] = round((rate['pending'] / rate['total_scheduled'] * 100), 2) if rate['total_scheduled'] else 0

        # Highest reschedule by source
        # Primary: use reschedule_count from JobApplication
        # Fallback: count from Booking table (candidates with >1 booking = rescheduled)
        reschedule_by_source = (
            app_qs.filter(reschedule_count__gt=0)
            .values('source')
            .annotate(
                total_reschedules=Sum('reschedule_count'),
                candidate_count=Count('id')
            )
            .order_by('-total_reschedules')
        )
        SOURCE_DISPLAY = dict(JobApplication.SOURCE_CHOICES)

        if reschedule_by_source.exists():
            reschedule_source_list = [
                {
                    'source': r['source'],
                    'source_display': SOURCE_DISPLAY.get(r['source'], r['source']),
                    'total_reschedules': r['total_reschedules'],
                    'candidate_count': r['candidate_count'],
                }
                for r in reschedule_by_source
            ]
        else:
            # Fallback: count from Booking table - candidates with multiple bookings
            from booking.models import Booking as BookingModel
            booking_counts = (
                BookingModel.objects.filter(candidate__in=app_qs)
                .values('candidate_id')
                .annotate(booking_count=Count('id'))
                .filter(booking_count__gt=1)
            )
            # Group by source
            rescheduled_app_ids = [b['candidate_id'] for b in booking_counts]
            reschedule_fallback = (
                app_qs.filter(id__in=rescheduled_app_ids)
                .values('source')
                .annotate(
                    candidate_count=Count('id'),
                )
                .order_by('-candidate_count')
            )
            # For each source, sum up (booking_count - 1) as reschedule count
            booking_map = {b['candidate_id']: b['booking_count'] - 1 for b in booking_counts}
            source_reschedule_totals = defaultdict(int)
            for app in app_qs.filter(id__in=rescheduled_app_ids).values('id', 'source'):
                source_reschedule_totals[app['source']] += booking_map.get(app['id'], 0)

            reschedule_source_list = [
                {
                    'source': r['source'],
                    'source_display': SOURCE_DISPLAY.get(r['source'], r['source']),
                    'total_reschedules': source_reschedule_totals.get(r['source'], 0),
                    'candidate_count': r['candidate_count'],
                }
                for r in reschedule_fallback
            ]
            reschedule_source_list.sort(key=lambda x: x['total_reschedules'], reverse=True)

        section5['highest_reschedule_by_source'] = reschedule_source_list


        # Stage turnaround times (calculated from sequential transition turnaround times)
        avg_between = section5.get('avg_time_between_rounds_days', [])
        avg_times = [
            {
                'stage': f"{item['from_round']} -> {item['to_round']}",
                'avg_days': item['avg_days']
            }
            for item in avg_between
            if item.get('avg_days', 0.0) > 0.0 and item.get('num_applications', 0) > 0
        ]
        if avg_times:
            slowest = max(avg_times, key=lambda x: x['avg_days'])
            fastest = min(avg_times, key=lambda x: x['avg_days'])
            section5['slowest_stage'] = {'stage_name': slowest['stage'], 'avg_days': slowest['avg_days']}
            section5['fastest_stage'] = {'stage_name': fastest['stage'], 'avg_days': fastest['avg_days']}
        else:
            section5['slowest_stage'] = {'stage_name': 'N/A', 'avg_days': 0.0}
            section5['fastest_stage'] = {'stage_name': 'N/A', 'avg_days': 0.0}
        return section5

    def calc_approval_note_analytics(self, job_qs, date_range, target_users=None, user=None, user_role=None):
        section6 = {}
        date_from, date_to = date_range
        from datetime import datetime, time
        from django.utils import timezone
        
        base_q = Q(candidate__job__in=job_qs)
        if target_users:
            base_q &= (Q(manager__in=target_users) | Q(created_by__in=target_users))
        
        # For HR role (not hr_manager or admin), only show notes sent by the HR user themselves
        if user_role == 'hr' and user and not target_users:
            base_q &= Q(created_by=user)
            
        def make_date_q(field_name):
            q = Q()
            if date_from:
                dt_from = timezone.make_aware(datetime.combine(date_from, time.min))
                q &= Q(**{f"{field_name}__gte": dt_from})
            if date_to:
                dt_to = timezone.make_aware(datetime.combine(date_to, time.max))
                q &= Q(**{f"{field_name}__lte": dt_to})
            return q

        created_q = make_date_q('created_at')
        approved_q = make_date_q('approved_at')
        
        delayed_threshold = timezone.now() - timedelta(hours=48)
        agg = ApprovalNote.objects.filter(base_q).aggregate(
            total_approval_notes_sent=Count('id', filter=created_q),
            approval_notes_approved=Count('id', filter=approved_q & ~Q(status__in=['approval_pending', 'approval_rejected'])),
            approval_notes_rejected=Count('id', filter=make_date_q('rejected_at') & Q(status='approval_rejected')),
            approval_notes_pending=Count('id', filter=Q(status='approval_pending')),
            delayed_approval_notes=Count('id', filter=Q(status='approval_pending', created_at__lt=delayed_threshold)),
            avg_time=Avg(F('approved_at') - F('created_at'), filter=approved_q & ~Q(status__in=['approval_pending', 'approval_rejected']))
        )
        
        section6.update({k: v for k, v in agg.items() if k != 'avg_time'})
        avg = agg.get('avg_time')
        section6['avg_time_to_approve_days'] = round(avg.total_seconds() / 86400, 2) if avg else 0

        # Approver stats
        # Group by manager for all notes that had activity in the period
        activity_q = Q()
        if date_from or date_to:
            activity_q = make_date_q('updated_at')
            
        approver_stats_qs = ApprovalNote.objects.filter(base_q & activity_q)
        
        approver_stats = approver_stats_qs.values('manager_id','manager__name').annotate(
            sent=Count('id', filter=created_q),
            approved=Count('id', filter=approved_q & ~Q(status__in=['approval_pending', 'approval_rejected'])),
            rejected=Count('id', filter=make_date_q('rejected_at') & Q(status='approval_rejected')),
            avg_d=Avg(F('approved_at') - F('created_at'), filter=approved_q & ~Q(status__in=['approval_pending', 'approval_rejected']))
        )
        by_approver = []
        for a in approver_stats:
            avg_d = a['avg_d']
            avg_days = round(avg_d.total_seconds() / 86400, 2) if avg_d else 0
            by_approver.append({
                'approver_name': a['manager__name'] or 'Unknown',
                'approver_id': a['manager_id'],
                'sent': a['sent'],
                'approved': a['approved'],
                'rejected': a['rejected'],
                'avg_days': avg_days
            })
        section6['approval_notes_by_approver'] = by_approver
        return section6

    def calc_document_offer_process_timeline(self, broad_job_qs, date_range=None, company=None, user=None, user_role=None):
        from onboarding.models import JobApplicationDocument, ApprovalNote, OfferDocument
        from collections import defaultdict
        from datetime import datetime, time
        from django.utils import timezone
        
        section7 = {}
        date_from, date_to = date_range if date_range else (None, None)
        
        def make_date_q(field='updated_at'):
            q = Q()
            if date_from:
                dt_from = timezone.make_aware(datetime.combine(date_from, time.min))
                q &= Q(**{f"{field}__gte": dt_from})
            if date_to:
                dt_to = timezone.make_aware(datetime.combine(date_to, time.max))
                q &= Q(**{f"{field}__lte": dt_to})
            return q

        date_q = make_date_q('updated_at')
        
        # For HR role, filter jobs to only those assigned to the HR user
        filtered_job_qs = broad_job_qs
        if user_role == 'hr' and user:
            filtered_job_qs = broad_job_qs.filter(
                Q(assigned_to_internal_hr=user) | Q(assigned_internal_hrs=user) | Q(posted_by=user) | Q(closed_by=user)
            ).distinct()
        
        # Get application IDs that had ANY activity in these documents in the date range
        app_ids = set()
        
        if date_from or date_to:
            offer_apps = OfferDocument.objects.filter(application__job__in=filtered_job_qs).filter(date_q).values_list('application_id', flat=True)
            jad_apps = JobApplicationDocument.objects.filter(job_application__job__in=filtered_job_qs).filter(
                date_q | make_date_q('annexure_uploaded_at') | make_date_q('annexure_approved_at')
            ).values_list('job_application_id', flat=True)
            note_apps = ApprovalNote.objects.filter(candidate__job__in=filtered_job_qs).filter(date_q).values_list('candidate_id', flat=True)
            
            app_ids.update(offer_apps)
            app_ids.update(jad_apps)
            app_ids.update(note_apps)
        else:
            # No date filter, get all apps from filtered_job_qs
            app_ids = set(JobApplication.objects.filter(job__in=filtered_job_qs).values_list('id', flat=True)[:5000])
        
        app_ids = list(app_ids)[:5000] # safety limit
        
        offers = list(OfferDocument.objects.filter(application_id__in=app_ids).values('application_id', 'created_at', 'sent_at', 'signed_at', 'completed_at', 'status', 'updated_at'))
        jads = list(JobApplicationDocument.objects.filter(job_application_id__in=app_ids).values('job_application_id', 'joining_docs_status', 'created_at', 'updated_at', 'annexure_uploaded_at', 'annexure_approved_at', 'salary_annexure_approved'))
        notes = list(ApprovalNote.objects.filter(candidate_id__in=app_ids, status__in=['approved','docs_pending','docs_uploaded','review_docs','docs_approved','salary_annexure_prep','salary_annexure_review','approved_annexure','offer_pending','offer_sent','offer_accepted','offer_rejected','joining_pending','joined','joining_poned','docs_incomplete','docs_unclear'], approved_at__isnull=False).values('candidate_id', 'approved_at'))
        
        apps_data = defaultdict(dict)
        for j in jads: apps_data[j['job_application_id']]['jad'] = j
        for n in notes: apps_data[n['candidate_id']]['note'] = n
        for o in offers: apps_data[o['application_id']]['offer'] = o
            
        req_to_up_days, up_to_appr_days, appr_to_sal_days, sal_to_appr_days, offer_create_days, offer_sent_to_resp_days, offer_internal_appr_days = [], [], [], [], [], [], []

        for app_id, data in apps_data.items():
            jad, note, offer = data.get('jad'), data.get('note'), data.get('offer')
            if jad:
                td = (jad['updated_at'] - jad['created_at']).total_seconds() / 86400
                if td >= 0:
                    if jad['joining_docs_status'] == 'uploaded': req_to_up_days.append(td)
                    elif jad['joining_docs_status'] in ['approved', 'review_docs']:
                        req_to_up_days.append(td/2); up_to_appr_days.append(td/2)
            if note and jad and jad.get('annexure_uploaded_at'):
                td = (jad['annexure_uploaded_at'] - note['approved_at']).total_seconds() / 86400
                if td >= 0: appr_to_sal_days.append(td)
            if jad and jad.get('salary_annexure_approved') and jad.get('annexure_approved_at') and jad.get('annexure_uploaded_at'):
                td = (jad['annexure_approved_at'] - jad['annexure_uploaded_at']).total_seconds() / 86400
                if td >= 0: sal_to_appr_days.append(td)
            if note and offer and note.get('approved_at'):
                td = (offer['created_at'] - note['approved_at']).total_seconds() / 86400
                if td >= 0: offer_create_days.append(td)
            if offer:
                start, sent, comp, signed = offer.get('created_at'), offer.get('sent_at'), offer.get('completed_at'), offer.get('signed_at')
                end_resp = comp or signed or offer.get('updated_at')
                if sent and start:
                    td = (sent - start).total_seconds() / 86400
                    if td >= 0: offer_internal_appr_days.append(td)
                if offer['status'] in ['completed', 'signed', 'declined'] and sent and end_resp:
                    td = (end_resp - sent).total_seconds() / 86400
                    if td >= 0: offer_sent_to_resp_days.append(td)

        def avg_d(lst): return round(sum(lst) / len(lst), 2) if lst else 0.0
        section7.update({
            'avg_time_document_request_to_upload_days': avg_d(req_to_up_days),
            'avg_time_document_upload_to_approval_days': avg_d(up_to_appr_days),
            'avg_time_approval_to_salary_annexure_days': avg_d(appr_to_sal_days),
            'avg_time_salary_annexure_to_approval_days': avg_d(sal_to_appr_days),
            'avg_time_to_offer_letter_creation_days': avg_d(offer_create_days),
            'avg_time_offer_letter_to_approval_days': avg_d(offer_internal_appr_days),
            'avg_time_offer_letter_sent_to_response_days': avg_d(offer_sent_to_resp_days)
        })

        joined_q = Q(job__in=broad_job_qs, status='joined')
        if date_from or date_to:
            joined_q &= make_date_q('updated_at')
        joined_apps = JobApplication.objects.filter(joined_q)
        
        durations_days = [(app.updated_at - app.job.mrf.created_at).total_seconds() / 86400 for app in joined_apps if app.job and app.job.mrf and app.job.mrf.created_at and app.updated_at]
        section7['full_pipeline_avg_days'] = round(sum(durations_days) / len(durations_days), 2) if durations_days else 0
        
        stages = [('Document Request to Upload', section7['avg_time_document_request_to_upload_days']), ('Document Upload to Approval', section7['avg_time_document_upload_to_approval_days']), ('Approval to Salary Annexure', section7['avg_time_approval_to_salary_annexure_days']), ('Salary Annexure to Approval', section7['avg_time_salary_annexure_to_approval_days']), ('Offer Letter Creation', section7['avg_time_to_offer_letter_creation_days']), ('Offer Letter Approval/Sent', section7['avg_time_offer_letter_to_approval_days']), ('Offer Sent to Response', section7['avg_time_offer_letter_sent_to_response_days'])]
        bottleneck = max(stages, key=lambda x: x[1]) if any(s[1] > 0 for s in stages) else ('None', 0.0)
        section7['bottleneck_stage'] = {'stage_name': bottleneck[0], 'avg_days': bottleneck[1]}
        return section7

    def calc_overall_summary_kpis(self, mrf_qs, job_qs, app_qs, platform_app_qs, referral_qs, company, date_range=None):
        section8 = {}
        base_app_qs = JobApplication.objects.filter(job__company=company, is_active=True)
        
        section8['total_candidates'] = app_qs.count() + platform_app_qs.filter(is_touched=False).count() + referral_qs.filter(is_touched=False).count()
        section8['total_positions_filled'] = sum(j.positions_filled for j in job_qs)
        section8['total_positions_open'] = sum((j.no_of_positions - j.positions_filled) for j in job_qs)
        section8['total_positions'] = sum(j.no_of_positions for j in job_qs)
        section8['total_joining_pending_job_open_positions'] = sum(j.no_of_positions - j.positions_filled for j in job_qs if j.status == 'joining_pending')
        section8['total_joining_pending_job_count'] = sum(1 for j in job_qs if j.status == 'joining_pending')
        
        offer_sent_statuses = ['offer_sent', 'offer_accepted', 'offer_rejected', 'joined', 'joining_pending', 'joining_poned']
        offer_accepted_statuses = ['offer_accepted', 'joined', 'joining_poned', 'joining_pending']
        
        offer_sent_c = app_qs.filter(status__in=offer_sent_statuses).count()
        offer_accepted_c = app_qs.filter(status__in=offer_accepted_statuses).count()
        section8['overall_offer_acceptance_rate'] = round((offer_accepted_c / offer_sent_c * 100), 2) if offer_sent_c else 0

        joined_apps = app_qs.filter(status='joined')
        durations_hire = [(app.updated_at - app.created_at).total_seconds() / 86400 for app in joined_apps if app.updated_at and app.created_at]
        # section8['tat_days'] = round(sum(durations_hire) / len(durations_hire), 2) if durations_hire else 0

        # Inject new TAT metrics
        # Updated to use app_qs so that user_id and other filters are respected
        tat_metrics = calc_joining_tat(app_qs)
        section8["partial_joining_tat_days"] = tat_metrics["partial_joining_tat_days"]
        section8["final_joining_tat_days"] = tat_metrics["final_joining_tat_days"]

        # Source breakdown
        all_sources = {}
        for s in app_qs.values('source').annotate(c=Count('id')):
            all_sources[s['source']] = all_sources.get(s['source'], 0) + s['c']
        for s in platform_app_qs.values('source').annotate(c=Count('id')):
            all_sources[s['source']] = all_sources.get(s['source'], 0) + s['c']
        
        if all_sources:
            top_source = max(all_sources, key=all_sources.get)
            section8['top_sourcing_channel'] = {'source': top_source, 'count': all_sources[top_source]}
        else:
            section8['top_sourcing_channel'] = {'source': 'N/A', 'count': 0}

        # Active counts (ignores date filter to show live snapshot)
        # Using company-wide querysets for these KPIs to avoid being affected by the date range selected
        base_job_qs = Job.objects.filter(company=company, is_active=True)
        section8['active_jobs_count'] = base_job_qs.filter(is_active=True).count()
        # Count users assigned via FK *or* M2M to any active job in this company
        section8['active_consultancies_count'] = User.objects.filter(
            role='consultancy', company=company, is_active=True
        ).filter(
            Q(assigned_jobs__in=base_job_qs) | Q(consultancy_jobs__in=base_job_qs)
        ).distinct().count()
        section8['active_internal_hrs_count'] = User.objects.filter(
            role__in=['hr', 'hr_manager'], company=company, is_active=True
        ).filter(
            Q(assigned_internal_jobs__in=base_job_qs) | Q(internal_hr_jobs__in=base_job_qs)
        ).distinct().count()

        # Last 30 days metrics (Fixed: uses company-wide apps_qs instead of filtered app_qs)
        thirty_days_ago = timezone.now() - timedelta(days=30)
        section8['cvs_last_30_days'] = app_qs.filter(created_at__gte=thirty_days_ago).count()
        section8['offers_last_30_days'] = OfferDocument.objects.filter(
            application__in=app_qs,
            sent_at__gte=thirty_days_ago
        ).count()

        return section8

    def calc_onboarding_analytics(self, apps_qs, request=None):
        from onboarding.models import OnboardingCall, OnboardingTask, SurveyResponse

        survey_qs = SurveyResponse.objects.filter(
            job_application__in=apps_qs
        ).select_related('job_application', 'job_application__job').order_by('-submitted_at')
        survey_counts = dict(
            survey_qs.values('survey_type')
            .annotate(count=Count('id'))
            .values_list('survey_type', 'count')
        )
        surveys = [
            {
                'id': str(survey.id),
                'candidate_id': str(survey.job_application_id),
                'candidate_name': survey.job_application.candidate_name or 'N/A',
                'job_title': survey.job_application.job.job_title if survey.job_application.job else 'N/A',
                'survey_type': survey.survey_type,
                'survey_type_display': survey.get_survey_type_display(),
                'respondent_name': survey.respondent_name,
                'respondent_email': survey.respondent_email,
                'submitted_at': survey.submitted_at,
                'responses': survey.responses or {},
            }
            for survey in survey_qs
        ]

        call_qs = OnboardingCall.objects.filter(
            job_application__in=apps_qs
        ).select_related('job_application', 'job_application__job').order_by('-start_time', '-created_at')
        calls = [
            {
                'id': str(call.id),
                'candidate_id': str(call.job_application_id),
                'candidate_name': call.job_application.candidate_name or 'N/A',
                'job_title': call.job_application.job.job_title if call.job_application.job else 'N/A',
                'call_type': call.call_type,
                'call_type_display': call.get_call_type_display(),
                'organizer_email': call.organizer_email,
                'start_time': call.start_time,
                'end_time': call.end_time,
                'meeting_id': call.meeting_id,
                'meeting_link': call.meeting_link,
                'mom_notes': call.mom_notes,
                'transcript_file_url': (
                    request.build_absolute_uri(call.transcript_file.url)
                    if call.transcript_file and request
                    else call.transcript_file.url if call.transcript_file
                    else None
                ),
                'created_at': call.created_at,
            }
            for call in call_qs
        ]

        task_qs = OnboardingTask.objects.filter(
            task_list__job_application__in=apps_qs
        ).select_related(
            'task_list',
            'task_list__job_application',
            'task_list__job_application__job',
            'assigned_to',
        ).order_by('-created_at')
        task_counts = dict(
            task_qs.values('status')
            .annotate(count=Count('id'))
            .values_list('status', 'count')
        )
        tasks = [
            {
                'id': str(task.id),
                'candidate_id': str(task.task_list.job_application_id),
                'candidate_name': task.task_list.job_application.candidate_name or 'N/A',
                'job_title': task.task_list.job_application.job.job_title if task.task_list.job_application.job else 'N/A',
                'task_list_name': task.task_list.name,
                'title': task.title,
                'description': task.description,
                'status': task.status,
                'assigned_to': task.assigned_to.name if task.assigned_to else None,
                'due_date': task.due_date,
                'created_at': task.created_at,
                'updated_at': task.updated_at,
            }
            for task in task_qs
        ]

        return {
            'surveys': {
                'total_responses': len(surveys),
                'by_type': [
                    {
                        'survey_type': survey_type,
                        'survey_type_display': display,
                        'count': survey_counts.get(survey_type, 0),
                    }
                    for survey_type, display in SurveyResponse.SURVEY_TYPE_CHOICES
                ],
                'details': surveys,
            },
            'calls': {
                'total_calls': len(calls),
                'scheduled_calls': call_qs.filter(start_time__isnull=False).count(),
                'unscheduled_calls': call_qs.filter(start_time__isnull=True).count(),
                'by_type': [
                    {
                        'call_type': call_type,
                        'call_type_display': display,
                        'count': call_qs.filter(call_type=call_type).count(),
                    }
                    for call_type, display in OnboardingCall.CALL_TYPE_CHOICES
                ],
                'details': calls,
            },
            'tasks': {
                'total_tasks': sum(task_counts.values()),
                'by_status': [
                    {
                        'status': task_status,
                        'status_display': display,
                        'count': task_counts.get(task_status, 0),
                    }
                    for task_status, display in OnboardingTask.STATUS_CHOICES
                ],
                'details': tasks,
            },
        }

    def get_sections(self):
        """Override this in subclasses to return only allowed sections."""
        return []

    def get_role_filters(self, user):
        """Override this in subclasses to return filters."""
        return Q(), Q(), Q()

    def calc_summary_totals(self, mrf_qs, job_qs, app_qs, platform_app_qs, referral_qs, broad_job_qs=None):
        """Standard summary totals for quick dashboard cards.
        broad_job_qs: All jobs assigned to the user (ignoring date filter).
        Used for total_jobs so filtered-by-user views show all their jobs, not just period-created ones.
        """
        # Use broad_job_qs for total counts if provided (user_id filter scenario)
        jobs_for_count = job_qs
        
        consultancy_filter = Q(source='consultancy') | Q(submitted_by__role='consultancy')
        app_link_filter = ~consultancy_filter & (Q(source='application_link') | Q(application_link__isnull=False))

        agg_apps = app_qs.aggregate(
            direct_count=Count('id'),
            consultancy_count=Count('id', filter=consultancy_filter),
            app_link_count=Count('id', filter=app_link_filter),
        )
        direct_count = agg_apps['direct_count']
        consultancy_count = agg_apps['consultancy_count']
        app_link_count = agg_apps['app_link_count']
        
        platform_count = platform_app_qs.filter(is_touched=False).count()
        referral_count = referral_qs.filter(is_touched=False).count()
        combined_count = direct_count + platform_count + referral_count

        # Joining Pending in next 30 / 60 days
        from datetime import date
        today = date.today()
        agg_joining = app_qs.aggregate(
            next_30=Count('id', filter=Q(status='joining_pending', joining_date__isnull=False, joining_date__gte=today, joining_date__lte=today + timedelta(days=30))),
            next_60=Count('id', filter=Q(status='joining_pending', joining_date__isnull=False, joining_date__gte=today, joining_date__lte=today + timedelta(days=60)))
        )

        agg_mrf = mrf_qs.aggregate(
            total=Count('id'),
            on_hold=Count('id', filter=Q(status='on_hold'))
        )
        
        agg_jobs = jobs_for_count.aggregate(
            total=Count('id'),
            on_hold=Count('id', filter=Q(status='on_hold')),
            open_positions=Sum(F('no_of_positions') - F('positions_filled')),
            # Extra kwargs passed directly to Count() are silently ignored by Django.
            # Null-checks must be placed inside filter=Q(...) to actually apply.
            hr_only=Count('id', filter=(
                (Q(status='assigned_to_internal_hr') | Q(previous_status='assigned_to_internal_hr')) &
                Q(assigned_to_internal_hr__isnull=False) &
                Q(assigned_to_consultancy__isnull=True)
            )),
            consultancy_only=Count('id', filter=(
                (Q(status='assigned_to_consultancy') | Q(previous_status='assigned_to_consultancy')) &
                Q(assigned_to_consultancy__isnull=False) &
                Q(assigned_to_internal_hr__isnull=True)
            )),
            both=Count('id', filter=(
                (Q(status='assigned_to_both') | Q(previous_status='assigned_to_both')) &
                Q(assigned_to_internal_hr__isnull=False) &
                Q(assigned_to_consultancy__isnull=False)
            ))
        )

        return {
            "total_mrfs": agg_mrf['total'],
            "total_mrfs_on_hold": agg_mrf['on_hold'],
            "total_jobs": agg_jobs['total'],
            "total_jobs_on_hold": agg_jobs['on_hold'],
            "total_combined_cv_count": combined_count,
            "joining_pending_next_30_days": agg_joining['next_30'],
            "joining_pending_next_60_days": agg_joining['next_60'],
            "cv_counts": {
                "direct_applications": direct_count,
                "consultancy": consultancy_count,
                "application_link": app_link_count,
                "platform_applications": platform_count,
                "referrals": referral_count,
                "combined": combined_count,
                "total": combined_count
            },
            "total_open_positions": agg_jobs['open_positions'] or 0,
            "jobs_by_assignment": {
                "hr_only": agg_jobs['hr_only'],
                "consultancy_only": agg_jobs['consultancy_only'],
                "both": agg_jobs['both']
            }
        }

    def get(self, request):
        ctx, err = self.get_common_querysets(request)
        if err:
            return Response({"detail": err}, status=status.HTTP_400_BAD_REQUEST)

        mrf_qs, job_qs, broad_job_qs, app_qs, platform_app_qs, referral_qs, company, date_filter, target_user, date_from, date_to = ctx["mrf_qs"], ctx["job_qs"], ctx["broad_job_qs"], ctx["app_qs"], ctx["platform_app_qs"], ctx["referral_qs"], ctx["company"], ctx["date_filter"], ctx.get("target_user"), ctx.get("date_from"), ctx.get("date_to")
        allowed_sections = self.get_sections()

        # Resolve Interviewer Entities using Email via Booking table for reliability
        interviewer_app_ids = None
        interviewer_names = []
        target_users = ctx.get("target_users", [])
        
        if target_users:
            from slots.models import Interviewer
            from booking.models import Booking
            target_emails = [u.email for u in target_users if u.email]
            
            if target_emails:
                interviewers = Interviewer.objects.filter(email__in=target_emails)
                interviewer_names = list(interviewers.values_list('name', flat=True))
                
                # Get all application IDs where these users were an interviewer or attendee
                interviewer_app_ids = list(Booking.objects.filter(
                    Q(interviewer__in=interviewers) | Q(attendees__in=interviewers)
                ).values_list('candidate_id', flat=True).distinct())

            for tu in target_users:
                if tu.name and tu.name not in interviewer_names:
                    interviewer_names.append(tu.name)
        
        # Determine which sections to return
        requested_sections_raw = request.query_params.get('sections', '')
        if not requested_sections_raw:
            requested_sections = allowed_sections
        else:
            requested_sections = [s for s in requested_sections_raw.split(',') if s in allowed_sections]

        data = {
            "summary": self.calc_summary_totals(mrf_qs, job_qs, app_qs, platform_app_qs, referral_qs, broad_job_qs),
            "user_details": [UserSerializer(u).data for u in ctx["target_users"]] if ctx.get("target_users") else [UserSerializer(ctx["user"]).data]
        }

        # Include summary and TAT metrics only if specifically requested or if fetching all sections
        if not requested_sections_raw or 'overall_summary_kpis' in requested_sections:
            data["summary"] = self.calc_summary_totals(mrf_qs, job_qs, app_qs, platform_app_qs, referral_qs, broad_job_qs)
            # Inject new TAT metrics
            tat_metrics = calc_joining_tat(app_qs)
            data["partial_joining_tat_days"] = tat_metrics["partial_joining_tat_days"]
            data["final_joining_tat_days"] = tat_metrics["final_joining_tat_days"]
        if 'mrf_analytics' in requested_sections and not ctx.get('all_consultancy'):
            data['mrf_analytics'] = self.calc_mrf_analytics(mrf_qs, department_ids=ctx.get('department_ids'), designation_ids=ctx.get('designation_ids'))
        if 'job_assignment_analytics' in requested_sections:
            target_user_ids = [str(u.id) for u in ctx['target_users']] if ctx.get('target_users') else None
            data['job_assignment_analytics'] = self.calc_job_assignment_analytics(job_qs, request.user.role, target_user_ids, request.user)
        # Calculate Total Completed Rounds (synchronized with Section 5)
        # Uses the same logic as calc_interview_round_time_analytics
        if 'cv_resume_source_analytics' in requested_sections:
            fb_filter = Q(job_application__job__in=broad_job_qs)
            from datetime import datetime, time
            from django.utils import timezone
            if date_from:
                dt_from = timezone.make_aware(datetime.combine(date_from, time.min))
                fb_filter &= Q(created_at__gte=dt_from)
            if date_to:
                dt_to = timezone.make_aware(datetime.combine(date_to, time.max))
                fb_filter &= Q(created_at__lte=dt_to)
            if interviewer_app_ids is not None: fb_filter &= Q(job_application_id__in=interviewer_app_ids)
            total_completed_interviews = InterviewFeedback.objects.filter(fb_filter).count()
            data['cv_resume_source_analytics'] = self.calc_cv_resume_source_analytics(app_qs, platform_app_qs, referral_qs, total_completed_interviews)
        if 'candidate_pipeline_funnel' in requested_sections:
            data['candidate_pipeline_funnel'] = self.calc_candidate_pipeline_funnel(app_qs, ctx.get("target_users"), interviewer_app_ids)
        if 'interview_round_time_analytics' in requested_sections:
            data['interview_round_time_analytics'] = self.calc_interview_round_time_analytics(app_qs, (date_from, date_to), company, interviewer_app_ids, broad_job_qs)
        if 'approval_note_analytics' in requested_sections:
            data['approval_note_analytics'] = self.calc_approval_note_analytics(broad_job_qs, (date_from, date_to), ctx.get("target_users"), request.user, request.user.role)
        if 'document_offer_process_timeline' in requested_sections:
            # Pass company to filter OfferDocuments correctly
            data['document_offer_process_timeline'] = self.calc_document_offer_process_timeline(broad_job_qs, (date_from, date_to), company, request.user, request.user.role)
        if 'onboarding_analytics' in requested_sections:
            data['onboarding_analytics'] = self.calc_onboarding_analytics(app_qs, request)
        if 'overall_summary_kpis' in requested_sections:
            data['overall_summary_kpis'] = self.calc_overall_summary_kpis(mrf_qs, job_qs, app_qs, platform_app_qs, referral_qs, company, (date_from, date_to))

        return Response(data, status=status.HTTP_200_OK)


# ══════════════════════════════════════════════════
# ROLE SPECIFIC VIEWS
# ══════════════════════════════════════════════════

class AdminAnalyticsAPIView(BaseAnalyticsView):
    """Full access to all analytics sections."""
    def get_sections(self):
        return [
            'mrf_analytics', 'job_assignment_analytics', 'cv_resume_source_analytics',
            'candidate_pipeline_funnel', 'interview_round_time_analytics', 
            'approval_note_analytics', 'document_offer_process_timeline',
            'onboarding_analytics', 'overall_summary_kpis'
        ]

class HRManagerAnalyticsAPIView(AdminAnalyticsAPIView):
    pass

class HRAnalyticsAPIView(BaseAnalyticsView):
    """HR Focus: CVs, Pipeline, Interviews, KPIs."""
    def get_role_filters(self, user):
        job_q = (Q(assigned_to_internal_hr=user) | Q(assigned_internal_hrs=user) | Q(posted_by=user) | Q(closed_by=user))
        app_q = Q(job__assigned_to_internal_hr=user) | Q(job__assigned_internal_hrs=user) | Q(job__posted_by=user) | Q(job__closed_by=user) | Q(submitted_by=user)
        mrf_q = Q(requested_by=user) | Q(approvals__approver=user)
        return mrf_q, job_q, app_q

    def get_sections(self):
        return [
            'cv_resume_source_analytics', 'candidate_pipeline_funnel',
            'interview_round_time_analytics', 'overall_summary_kpis',
            'job_assignment_analytics', 'approval_note_analytics',
            'document_offer_process_timeline', 'onboarding_analytics',
        ]

class DeptHeadAnalyticsAPIView(BaseAnalyticsView):
    """Dept Head Focus: MRFs, Jobs, Pipeline, KPIs."""
    def get_role_filters(self, user):
        mrf_q = Q(department=user.department)
        job_q = Q(department=user.department)
        app_q = Q(job__department=user.department)
        return mrf_q, job_q, app_q

    def get_sections(self):
        return [
            'mrf_analytics', 'job_assignment_analytics',
            'candidate_pipeline_funnel', 'onboarding_analytics',
            'overall_summary_kpis',
        ]

class ConsultancyAnalyticsAPIView(BaseAnalyticsView):
    """Consultancy Focus: CVs, Pipeline, KPIs."""
    def get_role_filters(self, user):
        job_q = (Q(assigned_to_consultancy=user) | Q(assigned_consultancies=user))
        app_q = (Q(application_link__created_by_id=user) | Q(submitted_by=user))
        return Q(id=None), job_q, app_q

    def get_sections(self):
        return ['candidate_pipeline_funnel', 'overall_summary_kpis', 'job_assignment_analytics']


class UserCompareAnalyticsAPIView(BaseAnalyticsView):
    """
    Takes multiple user_ids (e.g. ?user_ids=id1,id2) and returns an array of analytics 
    objects, one for each user, allowing for side-by-side comparison.
    """
    def get_sections(self):
        return [
            'mrf_analytics', 'job_assignment_analytics', 'cv_resume_source_analytics',
            'candidate_pipeline_funnel', 'interview_round_time_analytics', 
            'approval_note_analytics', 'document_offer_process_timeline',
            'onboarding_analytics', 'overall_summary_kpis'
        ]

    def get(self, request):
        raw_user_ids = []
        for val in request.query_params.getlist('user_ids'):
            if val is not None:
                for uid in str(val).split(','):
                    cleaned = uid.strip()
                    if cleaned and cleaned not in raw_user_ids:
                        raw_user_ids.append(cleaned)
        if not raw_user_ids:
            raw_user_ids = [uid.strip() for uid in request.query_params.get('user_ids', '').split(',') if uid.strip()]
            
        if len(raw_user_ids) < 2:
            return Response({"detail": "Please provide at least two user_ids for comparison (e.g. ?user_ids=id1,id2)"}, status=status.HTTP_400_BAD_REQUEST)
            
        comparison_results = []
        original_query_params = request.query_params.copy()
        
        for uid in raw_user_ids:
            temp_params = original_query_params.copy()
            if 'user_ids' in temp_params:
                # DRF QueryDict: to remove a list, we might need to delete it completely.
                del temp_params['user_ids']
            
            temp_params['user_id'] = uid
            request._request.GET = temp_params
            
            try:
                # We call the BaseAnalyticsView.get
                single_result_response = super().get(request)
                if single_result_response.status_code == 200:
                    comparison_results.append({
                        "user_id": uid,
                        "data": single_result_response.data
                    })
                else:
                    comparison_results.append({
                        "user_id": uid,
                        "error": single_result_response.data
                    })
            except Exception as e:
                comparison_results.append({
                    "user_id": uid,
                    "error": str(e)
                })
                
        request._request.GET = original_query_params
        return Response(comparison_results, status=status.HTTP_200_OK)


# Legacy / Redirect dispatcher
class AnalyticsAPIView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request):
        role = request.user.role
        role_map = {
            'admin': AdminAnalyticsAPIView,
            'hr_manager': HRManagerAnalyticsAPIView,
            'hr': HRAnalyticsAPIView,
            'department_head': DeptHeadAnalyticsAPIView,
            'consultancy': ConsultancyAnalyticsAPIView,
        }
        view_class = role_map.get(role)
        if not view_class:
            return Response({"detail": "Role not supported"}, status=status.HTTP_403_FORBIDDEN)
        return view_class.as_view()(request._request)

# ══════════════════════════════════════════════════════════════
# RECRUITMENT COST CRUD
# ══════════════════════════════════════════════════════════════
class RecruitmentCostViewSet(viewsets.ModelViewSet):
    """CRUD for RecruitmentCost entries (admin / hr_manager only)."""

    serializer_class = RecruitmentCostSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return RecruitmentCost.objects.filter(company=self.request.user.company)

    def perform_create(self, serializer):
        serializer.save(company=self.request.user.company)


# ══════════════════════════════════════════════════════════════
# CANDIDATE EXPERIENCE FEEDBACK – public submit
# ══════════════════════════════════════════════════════════════
class CandidateExperienceFeedbackSubmitView(APIView):
    """
    POST /api/dashboard/feedback/submit/
    Public endpoint – candidates submit feedback using a unique token.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        """
        Handle GET requests to retrieve the candidate info by token.
        Example: GET /api/dashboard/feedback/submit/?token=...
        """
        token = self.request.query_params.get('token')
        candidate_id = self.request.query_params.get('candidate_id')

        # Require at least one identifier – returning all records to anonymous
        # callers is a public data leak.
        if not token and not candidate_id:
            return Response(
                {"detail": "Either 'token' or 'candidate_id' query parameter is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            if token:
                fb = CandidateExperienceFeedback.objects.filter(
                    feedback_token=token
                )
            else:
                fb = CandidateExperienceFeedback.objects.filter(
                    application=candidate_id
                )
            
            if fb.exists():
                serializer = CandidateExperienceFeedbackSerializer(fb, many=True)
                return Response(serializer.data, status=status.HTTP_200_OK)
            else:
                return Response({"detail": "No feedback has been given till now."}, status=status.HTTP_204_NO_CONTENT)

        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def post(self, request):
        serializer = CandidateExperienceFeedbackSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        fb = serializer.save()
        return Response(
            {
                "message": "Thank you for your feedback!",
                "feedback_id": str(fb.id),
            },
            status=status.HTTP_200_OK,
        )

# ══════════════════════════════════════════════════════════════
# DASHBOARD EXPORT API
# ══════════════════════════════════════════════════════════════
class DashboardExportAPIView(BaseAnalyticsView):
    """
    GET /api/dashboard/export/
    Export full dashboard analytics to a multi-sheet Excel workbook.
    Supports all analytics filters: department, designation, job/job_ids, source/sources, user_id/user_ids, date_from, date_to, sections.
    """
    def get_role_view(self, request):
        role = request.user.role
        role_map = {
            'admin': AdminAnalyticsAPIView,
            'hr_manager': HRManagerAnalyticsAPIView,
            'hr': HRAnalyticsAPIView,
            'department_head': DeptHeadAnalyticsAPIView,
            'consultancy': ConsultancyAnalyticsAPIView,
        }
        view_class = role_map.get(role, AdminAnalyticsAPIView)
        role_view = view_class()
        role_view.request = request
        return role_view

    def get_role_filters(self, user):
        role_map = {
            'admin': AdminAnalyticsAPIView,
            'hr_manager': HRManagerAnalyticsAPIView,
            'hr': HRAnalyticsAPIView,
            'department_head': DeptHeadAnalyticsAPIView,
            'consultancy': ConsultancyAnalyticsAPIView,
        }
        view_class = role_map.get(user.role, AdminAnalyticsAPIView)
        return view_class().get_role_filters(user)

    def _style_header(self, ws, header_row=1):
        """Apply bold styling to header row."""
        from openpyxl.styles import Font, PatternFill, Alignment
        header_font = Font(bold=True, color="FFFFFF", size=11)
        header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        for cell in ws[header_row]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

    def _auto_width(self, ws):
        """Auto-adjust column widths based on content."""
        for col in ws.columns:
            max_len = 0
            col_letter = col[0].column_letter
            for cell in col:
                val = str(cell.value) if cell.value else ''
                max_len = max(max_len, len(val))
            ws.column_dimensions[col_letter].width = min(max_len + 4, 50)

    def get(self, request):
        ctx, error_msg = self.get_common_querysets(request)
        if error_msg:
            return Response({"detail": error_msg}, status=status.HTTP_400_BAD_REQUEST)

        mrf_qs = ctx['mrf_qs']
        job_qs = ctx['job_qs']
        broad_job_qs = ctx['broad_job_qs']
        app_qs = ctx['app_qs']
        platform_app_qs = ctx['platform_app_qs']
        referral_qs = ctx['referral_qs']
        company = ctx['company']
        date_from = ctx.get('date_from')
        date_to = ctx.get('date_to')
        target_user = ctx.get('target_user')
        target_users = ctx.get('target_users', [])

        role_view = self.get_role_view(request)
        allowed_sections = role_view.get_sections()
        requested_sections_raw = request.query_params.get('sections', '')
        if not requested_sections_raw:
            requested_sections = allowed_sections
        else:
            requested_sections = [s.strip() for s in requested_sections_raw.split(',') if s.strip() in allowed_sections]

        # ── Resolve interviewer_app_ids (same logic as analytics API) ──
        interviewer_app_ids = None
        if target_users:
            from slots.models import Interviewer
            from booking.models import Booking
            target_emails = [u.email for u in target_users if u.email]
            if target_emails:
                interviewers = Interviewer.objects.filter(email__in=target_emails)
                interviewer_app_ids = list(Booking.objects.filter(
                    Q(interviewer__in=interviewers) | Q(attendees__in=interviewers)
                ).values_list('candidate_id', flat=True).distinct())

        import openpyxl
        from django.http import HttpResponse

        wb = openpyxl.Workbook()
        default_sheet = wb.active
        created_sheets = []

        def add_sheet(title):
            if not created_sheets:
                default_sheet.title = title
                created_sheets.append(default_sheet)
                return default_sheet
            ws = wb.create_sheet(title)
            created_sheets.append(ws)
            return ws

        # ── Sheet 1: Summary Totals ──
        if not requested_sections_raw or 'overall_summary_kpis' in requested_sections:
            ws1 = add_sheet("Summary")
            summary = self.calc_summary_totals(mrf_qs, job_qs, app_qs, platform_app_qs, referral_qs, broad_job_qs)
            ws1.append(["Metric", "Value"])
            ws1.append(["Total MRFs", summary.get("total_mrfs", 0)])
            ws1.append(["Total MRFs On Hold", summary.get("total_mrfs_on_hold", 0)])
            ws1.append(["Total Jobs", summary.get("total_jobs", 0)])
            ws1.append(["Total Jobs On Hold", summary.get("total_jobs_on_hold", 0)])
            ws1.append(["Total Combined CVs", summary.get("total_combined_cv_count", 0)])
            cv_counts = summary.get("cv_counts", {})
            # ws1.append(["  Direct Applications", cv_counts.get("direct_applications", 0)])
            ws1.append(["  Consultancy", cv_counts.get("consultancy", 0)])
            ws1.append(["  Application Link", cv_counts.get("application_link", 0)])
            ws1.append(["  Platform Applications", cv_counts.get("platform_applications", 0)])
            ws1.append(["  Referrals", cv_counts.get("referrals", 0)])
            ws1.append(["Total Open Positions", summary.get("total_open_positions", 0)])
            ws1.append(["Joining Pending (Next 30 Days)", summary.get("joining_pending_next_30_days", 0)])
            ws1.append(["Joining Pending (Next 60 Days)", summary.get("joining_pending_next_60_days", 0)])
            jobs_assign = summary.get("jobs_by_assignment", {})
            ws1.append(["Jobs Assigned HR Only", jobs_assign.get("hr_only", 0)])
            ws1.append(["Jobs Assigned Consultancy Only", jobs_assign.get("consultancy_only", 0)])
            ws1.append(["Jobs Assigned Both", jobs_assign.get("both", 0)])
            tat = calc_joining_tat(app_qs)
            ws1.append(["Partial Joining TAT (Days)", tat.get("partial_joining_tat_days", 0)])
            ws1.append(["Final Joining TAT (Days)", tat.get("final_joining_tat_days", 0)])
            self._style_header(ws1)
            self._auto_width(ws1)

        # ── Sheet 2: MRF Analytics ──
        if 'mrf_analytics' in requested_sections and not ctx.get('all_consultancy'):
            try:
                mrf_data = self.calc_mrf_analytics(mrf_qs, department_ids=ctx.get('department_ids'), designation_ids=ctx.get('designation_ids'))
                ws2 = add_sheet("MRF Analytics")
                ws2.append(["Metric", "Value"])
                ws2.append(["Total MRF Raised", mrf_data.get("total_mrf_raised", 0)])
                ws2.append(["Total Approved", mrf_data.get("total_approved", 0)])
                ws2.append(["Total Rejected", mrf_data.get("total_rejected", 0)])
                ws2.append(["Total On Hold", mrf_data.get("total_on_hold", 0)])
                ws2.append(["Total Pending", mrf_data.get("total_pending", 0)])
                ws2.append(["MRF to Job Conversion Rate (%)", mrf_data.get("mrf_to_job_conversion_rate", 0)])
                ws2.append(["Avg MRF Approval Time (Days)", mrf_data.get("avg_mrf_approval_time_days", 0)])
                ws2.append([])
                ws2.append(["--- MRF By Department ---"])
                ws2.append(["Department", "Count", "Avg Approval Time (Days)"])
                for d in mrf_data.get("mrf_by_department", []):
                    ws2.append([d.get("department", "N/A"), d.get("count", 0), d.get("avg_approval_time_days", 0)])
                if mrf_data.get("mrf_by_designation"):
                    ws2.append([])
                    ws2.append(["--- MRF By Designation ---"])
                    ws2.append(["Designation", "Count", "Avg Approval Time (Days)"])
                    for d in mrf_data.get("mrf_by_designation", []):
                        ws2.append([d.get("designation", "N/A"), d.get("count", 0), d.get("avg_approval_time_days", 0)])
                ws2.append([])
                ws2.append(["--- Approval Funnel ---"])
                ws2.append(["Level", "Avg Time (Days)"])
                for f in mrf_data.get("approval_funnel", []):
                    ws2.append([f.get("level"), f.get("avg_time_days", 0)])
                ws2.append([])
                ws2.append(["--- On-Hold MRF Details ---"])
                ws2.append(["Level", "MRF Name", "Req No", "Held By", "Previous Status", "Reason", "Date"])
                for h in mrf_data.get("mrf_on_hold_details", []):
                    ws2.append([
                        h.get("approver_level"),
                        h.get("mrf_name"),
                        h.get("requisition_no"),
                        h.get("held_by"),
                        h.get("previous_status"),
                        h.get("reason"),
                        h.get("date"),
                    ])
                ws2.append([])
                ws2.append(["--- MRF Rejection Details ---"])
                ws2.append(["Level", "MRF Name", "Rejected By", "Reason", "Date"])
                for r in mrf_data.get("mrf_rejection_reasons", []):
                    ws2.append([
                        r.get("approver_level"),
                        r.get("mrf_name"),
                        r.get("rejected_by"),
                        r.get("reason"),
                        r.get("date"),
                    ])
                self._style_header(ws2)
                self._auto_width(ws2)
            except Exception:
                pass

        # ── Sheet 3: Job Assignment Analytics ──
        if 'job_assignment_analytics' in requested_sections:
            try:
                target_users_list = ctx.get('target_users')
                target_user_ids = [str(u.id) for u in target_users_list] if target_users_list else None
                job_data = self.calc_job_assignment_analytics(job_qs, request.user.role, target_user_ids, request.user)
                ws3 = add_sheet("Job Analytics")
                ws3.append(["Metric", "Value"])
                ws3.append(["Total Jobs Open", job_data.get("total_jobs_open", 0)])
                ws3.append(["Total Jobs Closed/Filled", job_data.get("total_jobs_closed", 0)])
                ws3.append(["Total Jobs On Hold", job_data.get("total_jobs_on_hold", 0)])
                ws3.append(["Jobs Assigned to Internal HR", job_data.get("jobs_assigned_to_internal_hr", 0)])
                ws3.append(["Jobs Assigned to Consultancy", job_data.get("jobs_assigned_to_consultancy", 0)])
                ws3.append(["Jobs Assigned to Both", job_data.get("jobs_assigned_to_both", 0)])
                ws3.append(["Jobs Unassigned", job_data.get("jobs_unassigned", 0)])
                ws3.append(["Avg Time To Assign (Days)", job_data.get("avg_time_to_assign_days", 0)])
                ws3.append([])
                ws3.append(["--- Status Breakdown ---"])
                ws3.append(["Status", "Count"])
                for k, v in job_data.get("job_status_breakdown", {}).items():
                    ws3.append([k, v])
                self._style_header(ws3)
                self._auto_width(ws3)
            except Exception:
                pass

        # ── Sheet 4: CV Source Analytics ──
        if 'cv_resume_source_analytics' in requested_sections:
            try:
                fb_filter = Q(job_application__job__in=broad_job_qs)
                from datetime import datetime as _dt, time as _t
                from django.utils import timezone as _tz
                if date_from:
                    fb_filter &= Q(created_at__gte=_tz.make_aware(_dt.combine(date_from, _t.min)))
                if date_to:
                    fb_filter &= Q(created_at__lte=_tz.make_aware(_dt.combine(date_to, _t.max)))
                # Mirror analytics API: apply interviewer filter to total_interviews count
                if interviewer_app_ids is not None:
                    fb_filter &= Q(job_application_id__in=interviewer_app_ids)
                total_interviews = InterviewFeedback.objects.filter(fb_filter).count()
                cv_data = self.calc_cv_resume_source_analytics(app_qs, platform_app_qs, referral_qs, total_interviews)
                ws4 = add_sheet("CVs By Source")
                ws4.append(["Metric", "Value"])
                ws4.append(["Total CVs Received", cv_data.get("total_cvs_received", 0)])
                ws4.append(["Duplicate CVs Count", cv_data.get("duplicate_cvs_count", 0)])
                ws4.append(["Duplicate CVs %", cv_data.get("duplicate_cvs_percentage", 0)])
                ws4.append(["Untouched CVs Count", cv_data.get("untouched_cvs_count", 0)])
                ws4.append([])
                ws4.append(["--- Direct Applications By Source ---"])
                ws4.append(["Source", "Count", "Percentage"])
                for s in cv_data.get("candidate_cvs_by_source", []):
                    ws4.append([s.get("source", ""), s.get("count", 0), s.get("percentage", 0)])
                ws4.append([])
                ws4.append(["--- Combined CVs By Source ---"])
                ws4.append(["Source", "Count", "Percentage"])
                for s in cv_data.get("combined_cvs_by_source", []):
                    ws4.append([s.get("source", ""), s.get("count", 0), s.get("percentage", 0)])
                ws4.append([])
                ws4.append(["--- CVs By Job ---"])
                ws4.append(["Job Title", "Total CVs"])
                for j in cv_data.get("cvs_by_job", []):
                    ws4.append([j.get("job_title", ""), j.get("total_cvs", 0)])
                ws4.append([])
                ws4.append(["--- CVs By Month ---"])
                ws4.append(["Month", "Count"])
                for m in cv_data.get("cvs_by_month", []):
                    ws4.append([m.get("month", ""), m.get("count", 0)])
                self._style_header(ws4)
                self._auto_width(ws4)
            except Exception:
                pass

        # ── Sheet 5: Pipeline Funnel ──
        if 'candidate_pipeline_funnel' in requested_sections:
            pipeline = self.calc_candidate_pipeline_funnel(app_qs, target_users, interviewer_app_ids)
            ws5 = add_sheet("Pipeline Funnel")
            ws5.append(["Stage", "Count"])
            for s in pipeline.get("funnel_stages", []):
                ws5.append([s.get("stage", ""), s.get("count", 0)])
            ws5.append([])
            ws5.append(["--- Drop-Off Rates ---"])
            ws5.append(["From Stage", "To Stage", "Drop-Off %"])
            for d in pipeline.get("drop_off_rates", []):
                ws5.append([d.get("from_stage", ""), d.get("to_stage", ""), d.get("drop_off_percentage", 0)])
            ws5.append([])
            ws5.append(["--- Candidates By Status ---"])
            ws5.append(["Status", "Count"])
            for k, v in pipeline.get("candidates_by_status", {}).items():
                ws5.append([k, v])
            ws5.append([])
            ws5.append(["Offer Acceptance Rate (%)", pipeline.get("offer_acceptance_rate", 0)])
            ws5.append(["Offer Rejection Rate (%)", pipeline.get("offer_rejection_rate", 0)])
            self._style_header(ws5)
            self._auto_width(ws5)

        # ── Sheet 6: Interview Round Analytics ──
        if 'interview_round_time_analytics' in requested_sections:
            try:
                interview_data = self.calc_interview_round_time_analytics(app_qs, (date_from, date_to), company, interviewer_app_ids, broad_job_qs)
                ws6 = add_sheet("Interview Analytics")
                ws6.append(["Avg Time to Shortlist (Days)", interview_data.get("avg_time_to_shortlist_days", 0)])
                ws6.append([])
                ws6.append(["--- Avg Time Between Rounds ---"])
                ws6.append(["From Round", "To Round", "Avg Days", "Num Applications"])
                for r in interview_data.get("avg_time_between_rounds_days", []):
                    ws6.append([r.get("from_round", ""), r.get("to_round", ""), r.get("avg_days", 0), r.get("num_applications", 0)])
                ws6.append([])
                ws6.append(["--- Round Completion Rate ---"])
                ws6.append(["Round", "Scheduled", "Pending", "Completed", "Shortlisted", "Rejected", "Not Moved", "Unassigned", "Pass Rate %"])
                for r in interview_data.get("round_completion_rate", []):
                    ws6.append([r.get("round_type", ""), r.get("total_scheduled", 0), r.get("pending", 0), r.get("completed", 0), r.get("shortlisted", 0), r.get("rejected", 0), r.get("not_moved_to_next", 0), r.get("unassigned_interviewer_count", 0), r.get("pass_rate_percentage", 0)])
                slowest = interview_data.get("slowest_stage", {})
                fastest = interview_data.get("fastest_stage", {})
                ws6.append([])
                ws6.append(["Slowest Stage", slowest.get("stage_name", "N/A"), slowest.get("avg_days", 0)])
                ws6.append(["Fastest Stage", fastest.get("stage_name", "N/A"), fastest.get("avg_days", 0)])
                self._style_header(ws6)
                self._auto_width(ws6)
            except Exception:
                pass

        # ── Sheet 7: Approval Notes ──
        if 'approval_note_analytics' in requested_sections:
            try:
                approval_data = self.calc_approval_note_analytics(broad_job_qs, (date_from, date_to), ctx.get('target_users'), request.user, request.user.role)
                ws7 = add_sheet("Approval Notes")
                ws7.append(["Metric", "Value"])
                ws7.append(["Total Approval Notes Sent", approval_data.get("total_approval_notes_sent", 0)])
                ws7.append(["Approved", approval_data.get("approval_notes_approved", 0)])
                ws7.append(["Rejected", approval_data.get("approval_notes_rejected", 0)])
                ws7.append(["Pending", approval_data.get("approval_notes_pending", 0)])
                ws7.append(["Avg Time To Approve (Days)", approval_data.get("avg_time_to_approve_days", 0)])
                ws7.append(["Delayed (>48hrs)", approval_data.get("delayed_approval_notes", 0)])
                ws7.append([])
                ws7.append(["--- By Approver ---"])
                ws7.append(["Approver", "Sent", "Approved", "Rejected", "Avg Days"])
                for a in approval_data.get("approval_notes_by_approver", []):
                    ws7.append([a.get("approver_name", ""), a.get("sent", 0), a.get("approved", 0), a.get("rejected", 0), a.get("avg_days", 0)])
                self._style_header(ws7)
                self._auto_width(ws7)
            except Exception:
                pass

        # ── Sheet 8: Document & Offer Timeline ──
        if 'document_offer_process_timeline' in requested_sections:
            try:
                doc_data = self.calc_document_offer_process_timeline(broad_job_qs, (date_from, date_to), company, request.user, request.user.role)
                ws8 = add_sheet("Document & Offer")
                ws8.append(["Metric", "Avg Days"])
                ws8.append(["Document Request to Upload", doc_data.get("avg_time_document_request_to_upload_days", 0)])
                ws8.append(["Document Upload to Approval", doc_data.get("avg_time_document_upload_to_approval_days", 0)])
                ws8.append(["Approval to Salary Annexure", doc_data.get("avg_time_approval_to_salary_annexure_days", 0)])
                ws8.append(["Salary Annexure to Approval", doc_data.get("avg_time_salary_annexure_to_approval_days", 0)])
                ws8.append(["Offer Letter Creation", doc_data.get("avg_time_to_offer_letter_creation_days", 0)])
                ws8.append(["Offer Letter to Approval", doc_data.get("avg_time_offer_letter_to_approval_days", 0)])
                ws8.append(["Offer Sent to Response", doc_data.get("avg_time_offer_letter_sent_to_response_days", 0)])
                ws8.append(["Full Pipeline Avg", doc_data.get("full_pipeline_avg_days", 0)])
                bottleneck = doc_data.get("bottleneck_stage", {})
                ws8.append([])
                ws8.append(["Bottleneck Stage", bottleneck.get("stage_name", "N/A")])
                ws8.append(["Bottleneck Avg Days", bottleneck.get("avg_days", 0)])
                self._style_header(ws8)
                self._auto_width(ws8)
            except Exception:
                pass

        if 'onboarding_analytics' in requested_sections:
            onboarding_data = self.calc_onboarding_analytics(app_qs, request)
            ws_onboarding = add_sheet("Onboarding")

            def append_safe_row(values):
                ws_onboarding.append([
                    "'" + value
                    if isinstance(value, str) and value.startswith(('=', '+', '-', '@', '\t', '\r'))
                    else value
                    for value in values
                ])

            ws_onboarding.append(["Onboarding Metric", "Value"])
            ws_onboarding.append(["Survey Responses", onboarding_data['surveys']['total_responses']])
            ws_onboarding.append(["Onboarding Calls", onboarding_data['calls']['total_calls']])
            ws_onboarding.append(["Scheduled Calls", onboarding_data['calls']['scheduled_calls']])
            ws_onboarding.append(["Unscheduled Calls", onboarding_data['calls']['unscheduled_calls']])
            ws_onboarding.append(["Onboarding Tasks", onboarding_data['tasks']['total_tasks']])
            for survey_type in onboarding_data['surveys']['by_type']:
                ws_onboarding.append([
                    f"Survey - {survey_type['survey_type_display']}",
                    survey_type['count'],
                ])
            for call_type in onboarding_data['calls']['by_type']:
                ws_onboarding.append([
                    f"Calls - {call_type['call_type_display']}",
                    call_type['count'],
                ])
            for status_data in onboarding_data['tasks']['by_status']:
                ws_onboarding.append([f"Tasks - {status_data['status_display']}", status_data['count']])

            ws_onboarding.append([])
            ws_onboarding.append(["--- Survey Responses ---"])
            append_safe_row([
                "Candidate", "Job", "Survey Type", "Respondent",
                "Respondent Email", "Submitted At", "Responses",
            ])
            for survey in onboarding_data['surveys']['details']:
                append_safe_row([
                    survey['candidate_name'], survey['job_title'],
                    survey['survey_type_display'], survey['respondent_name'],
                    survey['respondent_email'], survey['submitted_at'],
                    json.dumps(survey['responses'], ensure_ascii=False, default=str),
                ])

            ws_onboarding.append([])
            ws_onboarding.append(["--- Onboarding Calls ---"])
            append_safe_row([
                "Candidate", "Job", "Call Type", "Organizer", "Start Time",
                "End Time", "Meeting ID", "Meeting Link",
            ])
            for call in onboarding_data['calls']['details']:
                append_safe_row([
                    call['candidate_name'], call['job_title'],
                    call['call_type_display'], call['organizer_email'],
                    call['start_time'], call['end_time'],
                    call['meeting_id'], call['meeting_link'],
                ])

            ws_onboarding.append([])
            ws_onboarding.append(["--- Onboarding Tasks ---"])
            append_safe_row([
                "Candidate", "Job", "Task List", "Task", "Status",
                "Assigned To", "Due Date", "Description",
            ])
            for task in onboarding_data['tasks']['details']:
                append_safe_row([
                    task['candidate_name'], task['job_title'],
                    task['task_list_name'], task['title'], task['status'],
                    task['assigned_to'], task['due_date'], task['description'],
                ])
            self._style_header(ws_onboarding)
            self._auto_width(ws_onboarding)

        # ── Sheet 9: Overall KPIs ──
        if 'overall_summary_kpis' in requested_sections:
            try:
                kpi_data = self.calc_overall_summary_kpis(mrf_qs, job_qs, app_qs, platform_app_qs, referral_qs, company, (date_from, date_to))
                ws9 = add_sheet("Overall KPIs")
                ws9.append(["Metric", "Value"])
                ws9.append(["Total Candidates", kpi_data.get("total_candidates", 0)])
                # ws9.append(["Total Positions Filled", kpi_data.get("total_positions_filled", 0)])
                # ws9.append(["Total Positions Open", kpi_data.get("total_positions_open", 0)])
                ws9.append(["Overall Offer Acceptance Rate (%)", kpi_data.get("overall_offer_acceptance_rate", 0)])
                ws9.append(["Partial Joining TAT (Days)", kpi_data.get("partial_joining_tat_days", 0)])
                ws9.append(["Final Joining TAT (Days)", kpi_data.get("final_joining_tat_days", 0)])
                top_src = kpi_data.get("top_sourcing_channel", {})
                ws9.append(["Top Sourcing Channel", top_src.get("source", "N/A")])
                ws9.append(["Top Source Count", top_src.get("count", 0)])
                ws9.append(["Active Jobs", kpi_data.get("active_jobs_count", 0)])
                ws9.append(["Active Consultancies", kpi_data.get("active_consultancies_count", 0)])
                ws9.append(["Active Internal HRs", kpi_data.get("active_internal_hrs_count", 0)])
                ws9.append(["CVs Last 30 Days", kpi_data.get("cvs_last_30_days", 0)])
                ws9.append(["Offers Last 30 Days", kpi_data.get("offers_last_30_days", 0)])
                self._style_header(ws9)
                self._auto_width(ws9)
            except Exception:
                pass

        # ── Sheet 10: Raw CVs Breakdown ──
        if not requested_sections_raw or any(s in requested_sections for s in ['cv_resume_source_analytics', 'candidate_pipeline_funnel', 'overall_summary_kpis', 'cvs_breakdown']):
            ws10 = add_sheet("CVs Breakdown")
            cv_headers = [
                "Date Applied", "Candidate Name", "Email", "Phone",
                "Job Title", "Designation", "Department",
                "Status", "BGV Status", "Source", "Submitted By",
                "Exp (Years)", "Current CTC", "Expected CTC",
                "Notice Period", "Match Score"
            ]
            ws10.append(cv_headers)
            for app in app_qs.select_related('job', 'job__department', 'job__designation', 'submitted_by'):
                ws10.append([
                    app.created_at.strftime('%Y-%m-%d %H:%M:%S') if app.created_at else 'N/A',
                    app.candidate_name or 'N/A',
                    app.candidate_email or 'N/A',
                    app.candidate_phone or 'N/A',
                    app.job.job_title if app.job else 'N/A',
                    app.job.designation.name if (app.job and app.job.designation) else 'N/A',
                    app.job.department.name if (app.job and app.job.department) else 'N/A',
                    app.get_status_display(),
                    app.get_bgv_status_display(),
                    app.get_source_display(),
                    (app.submitted_by.name or app.submitted_by.email) if app.submitted_by else 'N/A',
                    str(app.experience_years) if app.experience_years is not None else 'N/A',
                    app.current_ctc or 'N/A',
                    app.expected_ctc or 'N/A',
                    app.notice_period or 'N/A',
                    str(app.match_score) if app.match_score is not None else 'N/A',
                ])
            self._style_header(ws10)
            self._auto_width(ws10)

        # Fallback if no sheets were added
        if not created_sheets:
            ws_empty = add_sheet("Summary")
            ws_empty.append(["Detail", "No data matches the selected sections or filters."])

        response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = 'attachment; filename="dashboard_analytics_export.xlsx"'
        from datetime import datetime
        for export_ws in wb.worksheets:
            for export_row in export_ws.iter_rows():
                for export_cell in export_row:
                    cell_value = export_cell.value
                    if isinstance(cell_value, datetime) and cell_value.tzinfo is not None:
                        export_cell.value = cell_value.replace(tzinfo=None)
        wb.save(response)
        return response