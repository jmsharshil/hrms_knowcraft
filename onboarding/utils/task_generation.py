# onboarding/utils/task_generation.py

from datetime import timedelta
from django.utils import timezone
from onboarding.models import OnboardingTaskList, OnboardingTask
from onboarding.utils.notifications import send_email


def get_or_create_task_list(app):
    existing = OnboardingTaskList.objects.filter(job_application=app).first()
    if existing:
        return existing, False
    try:
        return OnboardingTaskList.objects.get_or_create(
            job_application=app,
            defaults={"name": f"Onboarding — {app.candidate_name}"},
        )
    except Exception:
        existing = OnboardingTaskList.objects.filter(job_application=app).first()
        if existing:
            return existing, False
        raise


def create_task(app, title, description="", due_date=None, assigned_to=None, team=None):
    """
    Idempotent per (task_list, title) — daily check can call this every day for the
    same milestone without creating duplicates.
    """
    task_list, list_created = get_or_create_task_list(app)
    task, created = OnboardingTask.objects.get_or_create(
        task_list=task_list,
        title=title,
        defaults={
            "description": description,
            "due_date": due_date,
            "assigned_to": assigned_to,
        },
    )
    # Notify only when a NEW task is actually created. Do not gate this on
    # list_created: the task list normally already exists for later milestones.
    if created and team:
        from django.conf import settings
        from onboarding.utils.notifications import resolve_internal_emails
        from onboarding.utils.cc_rules import normalize_single_recipient_and_cc

        internal_hrs = []
        try:
            internal_hrs = sorted(resolve_internal_emails(app, ["hr"]), key=str.lower)
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "Could not resolve internal HR recipients for onboarding task notification"
            )

        if team == "it":
            primary_candidate = (
                "solutions@jmsadvisory.in"
                if getattr(settings, "ONBOARDING_DEBUG_MINUTES", False)
                else "itsupport@knowcraft.in"
            )
            other_recipients = internal_hrs
        elif team in ("hr", "admin"):
            # Preserve the legacy primary recipient when present; include every
            # other assigned/internal notification address in CC.
            assigned_hr = getattr(
                getattr(app, "job", None), "assigned_to_internal_hr", None
            )
            assigned_hr_email = (
                (getattr(assigned_hr, "email", None) or "").strip()
                if assigned_hr else ""
            )
            primary_candidate = (
                assigned_hr_email
                if assigned_hr_email
                else (internal_hrs[0] if internal_hrs else None)
            )
            other_recipients = [
                addr for addr in internal_hrs
                if addr.lower() != (primary_candidate or "").lower()
            ]
        else:
            primary_candidate = None
            other_recipients = internal_hrs

        if primary_candidate:
            primary_to, cc_recipients = normalize_single_recipient_and_cc(
                primary_candidate,
                other_recipients,
                always_cc_hr=True,
            )

            subject = f"New Onboarding Task Assigned: {app.candidate_name}"
            due_text = (
                task.due_date.strftime("%d %b %Y")
                if getattr(task, "due_date", None)
                else "Not specified"
            )
            body = (
                f"A new onboarding task has been created for {app.candidate_name}.\\n\\n"
                f"Task: {task.title}\\n"
                f"Due date: {due_text}\\n"
                f"Team: {team.upper()}\\n\\n"
                "Please log into the HRMS portal to review and complete the task."
            )

            html_template = f"""
            <html>
            <body style="margin:0;padding:24px;background:#f4f4f7;font-family:Arial,Helvetica,sans-serif;">
              <table align="center" cellpadding="0" cellspacing="0" width="100%" style="max-width:620px;background:#fff;border:1px solid #e0e3e9;border-radius:12px;">
                <tr><td style="padding:32px;color:#333;font-size:16px;">
                  <h2 style="color:#1f2937;">New Onboarding Task Assigned</h2>
                  <p>Dear Team,</p>
                  <p>A new onboarding task has been created and requires your team's attention.</p>
                  <p><strong>Candidate:</strong> {app.candidate_name}</p>
                  <p><strong>Task:</strong> {task.title}</p>
                  <p><strong>Due date:</strong> {due_text}</p>
                  <p><strong>Assigned team:</strong> {team.upper()}</p>
                  <p>Please log into the HRMS portal to review and complete the task.</p>
                  <p>Warm Regards,<br><strong>Team – HR</strong><br>Knowcraft Analytics Private Limited.</p>
                </td></tr>
              </table>
            </body>
            </html>
            """

            send_email(
                to=primary_to,
                subject=subject,
                text=body,
                template=html_template,
                cc=cc_recipients,
                use_default_cc=False,
                event="onboarding_task_created",
                email_type="internal",
                candidate=app,
            )
        else:
            import logging
            logging.getLogger(__name__).warning(
                "Onboarding task '%s' was created for candidate %s, but no notification "
                "recipient could be resolved for team '%s'.",
                task.title,
                getattr(app, "id", None),
                team,
            )

    return task, created


def create_milestone_tasks(app, milestone_key, joining_date):
    """
    Central place mapping each diagram milestone -> concrete OnboardingTask rows,
    branched by joining_type / hotel_required / bond_required.
    Called from daily_onboarding_check at the matching days_until_joining branch.
    """
    is_office = app.job.job_type == "work_from_office"

    if milestone_key == "DOJ_MINUS_15":
        create_task(app, "Procure laptop", due_date=joining_date - timedelta(days=10), team="it")
        if not is_office:
            create_task(app, "VPN setup (remote joiner)", due_date=joining_date - timedelta(days=10), team="it")

    elif milestone_key == "DOJ_MINUS_7":
        if is_office:
            create_task(app, "Notify HOD of office joining", due_date=joining_date - timedelta(days=6), team="hr")
            create_task(app, "Prepare ID card / desk / access card", due_date=joining_date - timedelta(days=1), team="admin")
        else:
            create_task(app, "Confirm laptop dispatch (remote joiner)", due_date=joining_date - timedelta(days=1), team="admin")

    elif milestone_key == "DOJ_0_DOCS":
        create_task(app, "Generate statutory documents", due_date=joining_date, team="hr")
        create_task(app, "Send documents for e-signature via Flowace", due_date=joining_date, team="hr")
        if getattr(app, "bond_required", False):
            create_task(app, "Include Employment Bond in esign packet", due_date=joining_date, team="hr")

    elif milestone_key == "DOJ_PLUS_1_ESIGN_REMINDER":
        create_task(app, "Check for unsigned esign documents", due_date=joining_date + timedelta(days=1), team="hr")

    elif milestone_key == "DOJ_PLUS_7_BGV":
        create_task(app, "Re-check BGV status", due_date=joining_date + timedelta(days=7), team="hr")

    elif milestone_key == "DOJ_PLUS_30_SURVEY":
        create_task(app, "Send Day 30 satisfaction survey", due_date=joining_date + timedelta(days=30), team="hr")

    elif milestone_key == "DOJ_PLUS_45_CHECKIN":
        create_task(app, "Schedule Day 45 check-in call", due_date=joining_date + timedelta(days=45), team="hr")

    elif milestone_key == "DOJ_PLUS_90_FINAL":
        create_task(app, "Schedule Day 90 final review", due_date=joining_date + timedelta(days=90), team="hr")
        create_task(app, "Close IT ManageEngine ticket", due_date=joining_date + timedelta(days=90), team="it")