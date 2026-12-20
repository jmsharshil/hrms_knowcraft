"""Insight-led onboarding analytics built from existing HRMS records.

No model changes are required. Missing historical event timestamps are reported as
unknown rather than inferred from generic updated_at fields.
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.utils import timezone


def _label(value, choices=None):
    if choices:
        return dict(choices).get(value, value or "Not started")
    return (value or "Not started").replace("_", " ").title()


def _pct(numerator, denominator):
    return round((numerator / denominator) * 100, 1) if denominator else 0


def _days_between(start, end):
    if not start or not end:
        return None
    try:
        return round((end - start).total_seconds() / 86400, 1)
    except (AttributeError, TypeError):
        return None


def calculate_onboarding_analytics(apps_qs, request=None):
    """Return milestone funnel, bottleneck diagnosis, actions and legacy detail keys."""
    from onboarding.models import (
        OnboardingCall, OnboardingTask, OnboardingForm, SurveyResponse,
        JobApplicationDocument, OfferDocument, DocumentEsignTask,
    )

    today = timezone.localdate()
    apps = list(apps_qs.select_related("job", "job__department", "job__designation"))
    app_ids = [app.pk for app in apps]
    if not app_ids:
        return {
            "summary": {"employees": 0, "joined": 0, "active": 0, "at_risk": 0,
                        "overdue_actions": 0, "milestone_completion_rate": 0},
            "milestones": [], "bottlenecks": [], "priority_actions": [],
            "department_comparison": [], "employee_journeys": [],
            "surveys": {"total_responses": 0, "by_type": [], "details": []},
            "calls": {"total_calls": 0, "scheduled_calls": 0, "unscheduled_calls": 0, "by_type": [], "details": []},
            "tasks": {"total_tasks": 0, "by_status": [], "details": []},
        }

    docs_by_app = {x.job_application_id: x for x in JobApplicationDocument.objects.filter(job_application_id__in=app_ids)}
    forms_by_app = {x.job_application_id: x for x in OnboardingForm.objects.filter(job_application_id__in=app_ids)}
    offers = list(OfferDocument.objects.filter(application_id__in=app_ids).order_by("-created_at"))
    offer_by_app = {}
    for item in offers:
        offer_by_app.setdefault(item.application_id, item)
    esign_by_app = defaultdict(list)
    for item in DocumentEsignTask.objects.filter(job_application_id__in=app_ids):
        esign_by_app[item.job_application_id].append(item)
    calls_by_app = defaultdict(list)
    call_qs = OnboardingCall.objects.filter(job_application_id__in=app_ids).select_related("job_application", "job_application__job").order_by("-start_time", "-created_at")
    for item in call_qs:
        calls_by_app[item.job_application_id].append(item)
    task_qs = OnboardingTask.objects.filter(task_list__job_application_id__in=app_ids).select_related(
        "task_list", "task_list__job_application", "task_list__job_application__job", "assigned_to"
    ).order_by("-created_at")
    tasks_by_app = defaultdict(list)
    for item in task_qs:
        tasks_by_app[item.task_list.job_application_id].append(item)
    survey_qs = SurveyResponse.objects.filter(job_application_id__in=app_ids).select_related("job_application", "job_application__job").order_by("-submitted_at")
    surveys_by_app = defaultdict(list)
    for item in survey_qs:
        surveys_by_app[item.job_application_id].append(item)

    # Milestone states are deliberately based on fields that actually exist.
    milestone_defs = [
        ("offer", "Offer acceptance", "Pre-joining", "Offer has not reached an accepted/signed state."),
        ("documents", "Joining documents", "Pre-joining", "Candidate documents are incomplete or awaiting HR review."),
        ("joining", "Joining confirmation", "Joining", "The candidate has not yet reached Joined status."),
        ("it_setup", "IT onboarding", "Joining", "The onboarding form / IT ticket reference is missing."),
        ("esign", "Statutory e-sign", "Post-joining", "One or more created e-sign documents are not completed."),
        ("day45", "Day 45 check-in", "Post-joining", "The Day 45 check-in is due or has not been completed."),
        ("day90", "Day 90 review", "Post-joining", "The Day 90 review is due or has not been completed."),
        ("tasks", "Onboarding tasks", "Post-joining", "One or more assigned onboarding tasks remain open or overdue."),
    ]
    stats = {key: {"key": key, "name": name, "phase": phase, "total": 0, "completed": 0,
                   "in_progress": 0, "pending": 0, "overdue": 0, "upcoming": 0, "not_applicable": 0,
                   "completion_rate": 0, "avg_completion_days": None, "employees": []}
             for key, name, phase, _ in milestone_defs}
    journeys, actions = [], []
    department_stats = defaultdict(lambda: {"department": "", "employees": 0, "at_risk": 0, "overdue_actions": 0})

    def add_stage(app, key, state, reason="", due=None, completed_at=None, owner=None, source_date=None):
        s = stats[key]
        if state == "not_applicable":
            s["not_applicable"] += 1
            return {"key": key, "name": s["name"], "status": state, "status_label": "Not applicable", "reason": reason}
        if state == "upcoming":
            s["upcoming"] += 1
            return {"key": key, "name": s["name"], "status": state, "status_label": "Upcoming", "reason": reason, "due_date": due.isoformat() if due else None}
        s["total"] += 1
        if state == "completed": s["completed"] += 1
        elif state == "overdue": s["overdue"] += 1
        elif state == "in_progress": s["in_progress"] += 1
        else: s["pending"] += 1
        record = {
            "candidate_id": str(app.pk), "candidate_name": app.candidate_name or "N/A",
            "job_title": app.job.job_title if getattr(app, "job", None) else "N/A",
            "department": (app.job.department.name if getattr(app, "job", None) and getattr(app.job, "department", None) else "Unassigned"),
            "joining_date": app.joining_date.isoformat() if app.joining_date else None,
            "status": state, "status_label": _label(state), "reason": reason,
            "due_date": due.isoformat() if due else None,
            "completed_at": completed_at.isoformat() if completed_at else None,
            "owner": owner,
        }
        s["employees"].append(record)
        if state in ("pending", "overdue"):
            actions.append({**record, "milestone": s["name"], "priority": "high" if state == "overdue" else "medium"})
        return {"key": key, "name": s["name"], "status": state, "status_label": _label(state), "reason": reason,
                "due_date": record["due_date"], "completed_at": record["completed_at"], "owner": owner}

    joined_count = 0
    for app in apps:
        app_id = app.pk
        department = app.job.department.name if getattr(app, "job", None) and getattr(app.job, "department", None) else "Unassigned"
        dept = department_stats[department]
        dept["department"] = department
        dept["employees"] += 1
        app_calls = calls_by_app[app_id]
        app_tasks = tasks_by_app[app_id]
        app_esign = esign_by_app[app_id]
        doc = docs_by_app.get(app_id)
        form = forms_by_app.get(app_id)
        offer = offer_by_app.get(app_id)
        app_surveys = surveys_by_app[app_id]
        stages = []

        # Offer: use explicit offer status / application status; no generic updated_at proxy.
        offer_done = app.status in ("offer_accepted", "docs_pending", "docs_uploaded", "review_docs", "docs_approved", "docs_incomplete", "docs_unclear", "joining_pending", "joining_poned", "joined") or (offer and offer.status in ("signed", "completed"))
        if offer_done:
            offer_date = getattr(offer, "completed_at", None) or getattr(offer, "signed_at", None) if offer else None
            stages.append(add_stage(app, "offer", "completed", "Offer accepted / signed.", completed_at=offer_date))
        elif offer and offer.status in ("sent", "viewed"):
            stages.append(add_stage(app, "offer", "in_progress", f"Offer is {offer.status}.", owner="Candidate"))
        elif app.status in ("offer_rejected", "rejected", "backed_out"):
            stages.append(add_stage(app, "offer", "not_applicable", "Candidate exited before onboarding."))
        else:
            stages.append(add_stage(app, "offer", "pending", "No accepted offer recorded."))

        # Joining documents.
        doc_status = getattr(doc, "joining_docs_status", None) if doc else None
        if doc_status == "approved" or app.status in ("docs_approved", "joining_pending", "joining_poned", "joined"):
            stages.append(add_stage(app, "documents", "completed", "Joining documents approved.", completed_at=getattr(doc, "document_approved_at", None) if doc else None))
        elif doc_status in ("uploaded", "unclear", "incomplete") or app.status in ("docs_uploaded", "review_docs", "docs_incomplete", "docs_unclear"):
            stages.append(add_stage(app, "documents", "in_progress", f"Document review state: {doc_status or app.status}."))
        elif app.status in ("rejected", "backed_out", "offer_rejected"):
            stages.append(add_stage(app, "documents", "not_applicable", "Candidate exited before document collection."))
        else:
            stages.append(add_stage(app, "documents", "pending", "Joining documents are not yet approved.", due=app.joining_date, owner="Candidate / HR"))

        is_joined = app.status == "joined" or bool(getattr(app, "joining_date", None) and (app.status or "").startswith("terminated_"))
        if is_joined:
            joined_count += 1
            stages.append(add_stage(app, "joining", "completed", "Application reached Joined status."))
        elif app.status in ("joining_pending", "joining_poned"):
            state = "overdue" if app.joining_date and app.joining_date < today else "pending"
            stages.append(add_stage(app, "joining", state, f"Current application status: {app.status}.", due=app.joining_date, owner="HR / Candidate"))
        elif app.status in ("rejected", "backed_out", "offer_rejected"):
            stages.append(add_stage(app, "joining", "not_applicable", "Candidate exited before joining."))
        else:
            stages.append(add_stage(app, "joining", "pending", f"Current application status: {app.status}.", due=app.joining_date, owner="HR"))

        # IT form/ticket: ticket_ref is the only completion evidence in this model.
        if form and form.ticket_ref:
            stages.append(add_stage(app, "it_setup", "completed", f"IT onboarding ticket {form.ticket_ref} is recorded."))
        elif form:
            stages.append(add_stage(app, "it_setup", "in_progress", "Onboarding form exists but no IT ticket reference is recorded.", owner="HR / IT"))
        elif app.status in ("rejected", "backed_out", "offer_rejected"):
            stages.append(add_stage(app, "it_setup", "not_applicable", "Candidate exited before IT onboarding."))
        else:
            stages.append(add_stage(app, "it_setup", "pending", "No onboarding form found.", due=app.joining_date, owner="HR"))

        # eSign: evaluate only documents actually created for the candidate.
        if app_esign:
            done_esign = sum(x.status == "completed" for x in app_esign)
            if done_esign == len(app_esign): state = "completed"
            elif any(x.status in ("sent", "viewed", "signed", "ready", "reminded") for x in app_esign): state = "in_progress"
            else: state = "pending"
            pending_types = [x.get_doc_type_display() for x in app_esign if x.status != "completed"]
            stages.append(add_stage(app, "esign", state, f"{done_esign}/{len(app_esign)} created documents completed." + (f" Pending: {', '.join(pending_types[:4])}." if pending_types else ""), owner="Candidate / HR"))
        else:
            stages.append(add_stage(app, "esign", "not_applicable", "No statutory e-sign tasks have been created; applicability cannot be inferred."))

        # Day 45 / 90: schedule due dates from DOJ; completion requires an end_time.
        for key, call_type, offset in (("day45", "d45", 45), ("day90", "d90", 90)):
            due = app.joining_date + timedelta(days=offset) if app.joining_date else None
            matching = [c for c in app_calls if c.call_type == call_type]
            completed_call = next((c for c in matching if c.end_time), None)
            scheduled_call = next((c for c in matching if c.start_time), None)
            if not is_joined:
                stages.append(add_stage(app, key, "not_applicable", "This post-joining milestone starts after the employee joins.", due=due))
            elif completed_call:
                stages.append(add_stage(app, key, "completed", "Call has a recorded end time.", due=due, completed_at=completed_call.end_time, owner=completed_call.organizer_email))
            elif scheduled_call:
                state = "overdue" if due and due < today and scheduled_call.start_time.date() < today else "in_progress"
                stages.append(add_stage(app, key, state, "Call is scheduled but no end time is recorded.", due=due, owner=scheduled_call.organizer_email))
            elif not due or due > today:
                stages.append(add_stage(app, key, "upcoming" if due else "pending", "Milestone is not yet due." if due else "Joining date is unavailable; due date cannot be calculated.", due=due, owner="HR / Manager"))
            else:
                stages.append(add_stage(app, key, "overdue", f"Day {offset} milestone has passed and no completed call is recorded.", due=due, owner="HR / Manager"))

        # Tasks are measured by due dates and explicit statuses.
        applicable_tasks = app_tasks
        if not applicable_tasks:
            stages.append(add_stage(app, "tasks", "not_applicable", "No onboarding task records exist for this employee."))
        else:
            open_tasks = [t for t in applicable_tasks if t.status != "completed"]
            overdue_tasks = [t for t in open_tasks if t.due_date and t.due_date < today]
            if not open_tasks: state = "completed"
            elif overdue_tasks: state = "overdue"
            elif any(t.status == "in_progress" for t in open_tasks): state = "in_progress"
            else: state = "pending"
            task_names = ", ".join(t.title for t in (overdue_tasks or open_tasks)[:3])
            stages.append(add_stage(app, "tasks", state, f"{len([t for t in applicable_tasks if t.status == 'completed'])}/{len(applicable_tasks)} tasks completed." + (f" Open: {task_names}." if task_names else ""), due=min((t.due_date for t in overdue_tasks if t.due_date), default=None), owner=(overdue_tasks or open_tasks)[0].assigned_to.name if (overdue_tasks or open_tasks) and (overdue_tasks or open_tasks)[0].assigned_to else None))

        at_risk = any(s["status"] == "overdue" for s in stages)
        if at_risk:
            dept["at_risk"] += 1
            dept["overdue_actions"] += sum(1 for s in stages if s["status"] == "overdue")
        journeys.append({
            "candidate_id": str(app.pk), "candidate_name": app.candidate_name or "N/A",
            "job_title": app.job.job_title if getattr(app, "job", None) else "N/A",
            "department": department, "joining_date": app.joining_date.isoformat() if app.joining_date else None,
            "application_status": app.status, "health": "At Risk" if at_risk else ("Completed" if is_joined and all(s["status"] in ("completed", "not_applicable", "upcoming") for s in stages) else "On Track"),
            "milestones": stages,
            "open_task_count": sum(1 for t in app_tasks if t.status != "completed"),
            "survey_count": len(app_surveys),
        })

    milestone_list = []
    for key, name, phase, _ in milestone_defs:
        item = stats[key]
        denominator = item["total"]
        item["completion_rate"] = _pct(item["completed"], denominator)
        # Duration is computed only where a real start and completion timestamp exist.
        # Only e-sign has both a genuine dispatch timestamp and completion timestamp.
        # Do not use updated_at or DOJ as a proxy for unrelated milestone TAT.
        durations = []
        if key == "esign":
            for task in DocumentEsignTask.objects.filter(
                job_application_id__in=app_ids, status="completed",
                sent_at__isnull=False, completed_at__isnull=False,
            ).only("sent_at", "completed_at"):
                elapsed = _days_between(task.sent_at, task.completed_at)
                if elapsed is not None and elapsed >= 0:
                    durations.append(elapsed)
        item["avg_completion_days"] = round(sum(durations) / len(durations), 1) if durations else None
        item["employees"] = sorted(item["employees"], key=lambda x: (x["status"] != "overdue", x["due_date"] or "9999", x["candidate_name"]))
        milestone_list.append(item)

    # Prioritise bottlenecks by number overdue, then pending, and provide evidence/reason.
    bottlenecks = []
    for item in milestone_list:
        exposed = item["overdue"] + item["pending"] + item["in_progress"]
        if not item["total"] or not exposed:
            continue
        bottlenecks.append({
            "milestone": item["name"], "key": item["key"], "phase": item["phase"],
            "affected_employees": exposed, "overdue": item["overdue"],
            "pending": item["pending"], "in_progress": item["in_progress"],
            "completion_rate": item["completion_rate"],
            "impact": "High" if item["overdue"] >= 3 or _pct(exposed, item["total"]) >= 40 else "Medium",
            "diagnosis": next((x[3] for x in milestone_defs if x[0] == item["key"]), "Review this milestone."),
            "suggested_action": {
                "documents": "Separate candidate-side missing uploads from HR-side review queues; clear the oldest pending reviews first.",
                "it_setup": "Review onboarding forms without ticket references and assign an HR/IT owner.",
                "esign": "Break down pending documents by type and identify whether the delay is with candidate signing or HR dispatch.",
                "day45": "Review overdue check-ins and assign the manager/HR owner to complete and record the meeting.",
                "day90": "Prioritise overdue final reviews and capture the meeting outcome.",
                "tasks": "Sort overdue tasks by assignee and due date; resolve workload concentration.",
                "joining": "Contact candidates whose joining date has passed and record postponement or final outcome.",
                "offer": "Review offers awaiting candidate response or HR dispatch.",
            }.get(item["key"], "Review the affected employee records."),
            "employees": item["employees"][:25],
        })
    bottlenecks.sort(key=lambda x: (x["overdue"], x["affected_employees"], -x["completion_rate"]), reverse=True)

    actions.sort(key=lambda x: (x["priority"] != "high", x["due_date"] or "9999", x["candidate_name"]))
    at_risk_count = sum(1 for row in journeys if row["health"] == "At Risk")
    overdue_action_count = sum(x["overdue"] for x in milestone_list)
    applicable_total = sum(x["total"] for x in milestone_list)
    completed_total = sum(x["completed"] for x in milestone_list)
    executive_insights = []
    if bottlenecks:
        lead = bottlenecks[0]
        executive_insights.append({
            "type": "bottleneck", "severity": lead["impact"].lower(),
            "title": f"{lead['milestone']} is the largest current bottleneck",
            "detail": f"{lead['affected_employees']} employees have open work at this milestone, including {lead['overdue']} overdue.",
            "action": lead["suggested_action"], "milestone_key": lead["key"],
        })
    if at_risk_count:
        executive_insights.append({
            "type": "risk", "severity": "high" if at_risk_count >= 3 else "medium",
            "title": f"{at_risk_count} employees need intervention",
            "detail": "At least one milestone due date has passed without a recorded completion.",
            "action": "Open Priority Actions and resolve the oldest overdue items first.",
        })
    department_risks = sorted(department_stats.values(), key=lambda x: (x["at_risk"], x["overdue_actions"]), reverse=True)
    if department_risks and department_risks[0]["at_risk"]:
        lead_dept = department_risks[0]
        executive_insights.append({
            "type": "department", "severity": "medium",
            "title": f"{lead_dept['department']} has the most at-risk employees",
            "detail": f"{lead_dept['at_risk']} of {lead_dept['employees']} employees in this department have overdue milestones.",
            "action": "Review the affected milestone owners and whether the delay is candidate-side, HR-side or manager-side.",
        })
    if not executive_insights:
        executive_insights.append({
            "type": "healthy", "severity": "low", "title": "No overdue milestone bottleneck detected",
            "detail": "There are no overdue milestones in the selected cohort based on available due dates.",
            "action": "Continue monitoring upcoming Day 45/90 reviews and tasks with approaching due dates.",
        })

    # Legacy sections remain available so existing clients do not break.
    survey_details = [{
        "id": str(s.id), "candidate_id": str(s.job_application_id),
        "candidate_name": s.job_application.candidate_name or "N/A",
        "job_title": s.job_application.job.job_title if s.job_application.job else "N/A",
        "survey_type": s.survey_type, "survey_type_display": s.get_survey_type_display(),
        "respondent_name": s.respondent_name, "respondent_email": s.respondent_email,
        "submitted_at": s.submitted_at, "responses": s.responses or {},
    } for s in survey_qs]
    call_details = [{
        "id": str(c.id), "candidate_id": str(c.job_application_id),
        "candidate_name": c.job_application.candidate_name or "N/A",
        "job_title": c.job_application.job.job_title if c.job_application.job else "N/A",
        "call_type": c.call_type, "call_type_display": c.get_call_type_display(),
        "organizer_email": c.organizer_email, "start_time": c.start_time, "end_time": c.end_time,
        "meeting_id": c.meeting_id, "meeting_link": c.meeting_link, "mom_notes": c.mom_notes,
        "transcript_file_url": request.build_absolute_uri(c.transcript_file.url) if c.transcript_file and request else (c.transcript_file.url if c.transcript_file else None),
        "created_at": c.created_at,
    } for c in call_qs]
    task_details = [{
        "id": str(t.id), "candidate_id": str(t.task_list.job_application_id),
        "candidate_name": t.task_list.job_application.candidate_name or "N/A",
        "job_title": t.task_list.job_application.job.job_title if t.task_list.job_application.job else "N/A",
        "task_list_name": t.task_list.name, "title": t.title, "description": t.description,
        "status": t.status, "assigned_to": t.assigned_to.name if t.assigned_to else None,
        "due_date": t.due_date, "created_at": t.created_at, "updated_at": t.updated_at,
    } for t in task_qs]
    survey_counts = Counter(s.survey_type for s in survey_qs)
    task_counts = Counter(t.status for t in task_qs)

    return {
        "summary": {
            "employees": len(apps), "joined": joined_count, "active": max(len(apps) - joined_count, 0),
            "at_risk": at_risk_count, "overdue_actions": overdue_action_count,
            "milestone_completion_rate": _pct(completed_total, applicable_total),
            "milestones_with_bottlenecks": len(bottlenecks),
        },
        "milestones": milestone_list,
        "bottlenecks": bottlenecks,
        "executive_insights": executive_insights,
        "priority_actions": actions[:100],
        "department_comparison": department_risks,
        "employee_journeys": journeys,
        "surveys": {
            "total_responses": len(survey_details),
            "by_type": [{"survey_type": key, "survey_type_display": label, "count": survey_counts.get(key, 0)} for key, label in SurveyResponse.SURVEY_TYPE_CHOICES],
            "details": survey_details,
        },
        "calls": {
            "total_calls": len(call_details), "scheduled_calls": call_qs.filter(start_time__isnull=False).count(),
            "unscheduled_calls": call_qs.filter(start_time__isnull=True).count(),
            "by_type": [{"call_type": key, "call_type_display": label, "count": call_qs.filter(call_type=key).count()} for key, label in OnboardingCall.CALL_TYPE_CHOICES],
            "details": call_details,
        },
        "tasks": {
            "total_tasks": sum(task_counts.values()),
            "by_status": [{"status": key, "status_display": label, "count": task_counts.get(key, 0)} for key, label in OnboardingTask.STATUS_CHOICES],
            "details": task_details,
        },
        "data_quality_notes": [
            "Completion dates are shown only where the source model stores an explicit event timestamp.",
            "IT onboarding is considered recorded when an onboarding form has a ticket reference; ticket closure is not available in this model.",
            "Day 45/90 calls are considered completed only when end_time is recorded.",
            "e-sign applicability is measured only for documents actually created; no task row is not treated as a failure.",
            "Historical stage turnaround is not inferred from updated_at because it can change for unrelated edits.",
        ],
    }
