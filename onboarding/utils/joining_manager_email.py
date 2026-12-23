import logging

import requests
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.utils import DatabaseError
from django.utils.html import escape
from django.utils import timezone

from .cc_rules import normalize_single_recipient_and_cc
from .sender import send_email

logger = logging.getLogger(__name__)

GRAPH_USERS_URL = "https://graph.microsoft.com/v1.0/users"


def _resolve_teams_user(identifier):
    """Resolve a manager email or exact display name using Microsoft Graph."""
    from slots.graph import get_graph_token

    identifier = (identifier or "").strip()
    if not identifier:
        return None

    try:
        validate_email(identifier)
        is_email = True
    except ValidationError:
        is_email = False

    if not is_email and "@" in identifier:
        logger.warning("Invalid manager email value %r; not searching Teams by name.", identifier)
        return None

    escaped_identifier = identifier.replace("'", "''")
    if is_email:
        filter_value = (
            f"mail eq '{escaped_identifier}' or "
            f"userPrincipalName eq '{escaped_identifier}'"
        )
    else:
        filter_value = f"displayName eq '{escaped_identifier}'"

    response = requests.get(
        GRAPH_USERS_URL,
        headers={"Authorization": f"Bearer {get_graph_token()}"},
        params={
            "$select": "displayName,mail,userPrincipalName",
            "$filter": filter_value,
            "$top": "10",
        },
        timeout=10,
    )
    response.raise_for_status()

    payload = response.json()
    users = payload.get("value") if isinstance(payload, dict) else None
    if not isinstance(users, list):
        logger.error(
            "Microsoft Graph returned an invalid user list while resolving manager value %r.",
            identifier,
        )
        return None

    identifier_key = identifier.casefold()
    matches = []
    for user in users:
        if not isinstance(user, dict):
            logger.warning("Ignoring an invalid Microsoft Graph user entry.")
            continue
        display_name = (user.get("displayName") or "").strip()
        email = (user.get("mail") or user.get("userPrincipalName") or "").strip()
        if is_email:
            email_matches = {
                (user.get("mail") or "").strip().casefold(),
                (user.get("userPrincipalName") or "").strip().casefold(),
            }
            is_match = identifier_key in email_matches
        else:
            is_match = display_name.casefold() == identifier_key

        if is_match and display_name and email:
            try:
                validate_email(email)
            except ValidationError:
                continue
            matches.append({"name": display_name, "email": email})

    if len(matches) != 1:
        logger.warning(
            "Expected one Microsoft 365 user for manager value %r; found %s.",
            identifier,
            len(matches),
        )
        return None

    return matches[0]


def send_joining_day_manager_email(application):
    """Send the joining-day manager notice once all three managers resolve."""
    if getattr(application, "is_joining_day_manager_email_sent", False):
        return False

    job = getattr(application, "job", None)
    if job and job.is_private:
        logger.info(
            "Skipping joining-day manager email for private job %s.",
            job.pk,
        )
        return False

    try:
        onboarding_form = application.onboarding_form
    except AttributeError:
        logger.warning(
            "Cannot send joining-day manager email for application %s: onboarding form is missing.",
            application.pk,
        )
        return False

    candidate_email = (
        getattr(application, "work_email", None)
        or getattr(application, "candidate_email", None)
        or ""
    ).strip()
    if not candidate_email:
        logger.warning(
            "Cannot send joining-day manager email for application %s: candidate email is missing.",
            application.pk,
        )
        return False
    try:
        validate_email(candidate_email)
    except ValidationError:
        logger.warning(
            "Cannot send joining-day manager email for application %s: candidate email is invalid.",
            application.pk,
        )
        return False

    manager_values = {
        "HOD": getattr(application, "hod_email", None),
        "team manager": (
            getattr(application, "team_manager_email", None)
            or (getattr(onboarding_form, "team_manager", None) if onboarding_form else None)
        ),
        "reporting manager": getattr(application, "reporting_manager_email", None),
    }
    missing = [
        role for role, value in manager_values.items()
        if not isinstance(value, str) or not value.strip()
    ]
    if missing:
        logger.info(
            "Joining-day manager email for application %s is waiting for: %s.",
            application.pk,
            ", ".join(missing),
        )
        return False

    resolved = {}
    for role, value in manager_values.items():
        user_match = None
        try:
            user_match = _resolve_teams_user(value)
        except Exception as e:
            logger.warning("Microsoft Graph lookup failed for %s (%s): %s", role, value, e)

        if not user_match:
            # Fallback to names & emails stored directly on application
            fallback_name = ""
            if role == "HOD":
                fallback_name = (getattr(application, "hod_name", None) or "").strip()
            elif role == "team manager":
                fallback_name = (
                    (getattr(application, "team_manager_name", None) or "").strip()
                    or (getattr(application, "reporting_manager_name", None) or "").strip()
                )
            elif role == "reporting manager":
                fallback_name = (getattr(application, "reporting_manager_name", None) or "").strip()

            if not fallback_name:
                fallback_name = value.split("@")[0].replace(".", " ").title() if "@" in value else value

            fallback_email = value if "@" in value else ""
            if not fallback_email and role == "team manager":
                fallback_email = getattr(application, "reporting_manager_email", None) or ""

            if fallback_email:
                user_match = {"name": fallback_name, "email": fallback_email}

        if user_match:
            resolved[role] = user_match

    unresolved = [role for role in manager_values if role not in resolved]
    if unresolved:
        logger.warning(
            "Joining-day manager email for application %s is waiting for valid manager matches: %s.",
            application.pk,
            ", ".join(unresolved),
        )
        return False

    candidate_name = (application.candidate_name or "").strip()
    subject = f"Joining Day Information - {candidate_name}"
    team_manager_name = (getattr(application, "team_manager_name", None) or "").strip() or resolved["team manager"]["name"]
    reporting_manager_name = (getattr(application, "reporting_manager_name", None) or "").strip() or resolved["reporting manager"]["name"]
    shift_timing = (
        (getattr(onboarding_form, "shift_timings", None) if onboarding_form else None)
        or (getattr(application, "shift_timings", None))
        or "8:30 AM to 6:00 PM"
    )
    shift_timing = str(shift_timing).strip()
    text = (
        f"Hi {candidate_name},\n\n"
        f"Please note that you will be a part of Mr. {team_manager_name}’s team, "
        f"and {reporting_manager_name} will be your Reporting Manager.\n\n"
        "Additionally, all requests related to Attendance Regularization (AR), "
        "Leave applications, Comp Off, Claims, and other approvals in ZingHR "
        "will be reviewed and approved by your Reporting Manager.\n\n"
        f"Your designated shift timing will be {shift_timing}.\n\n"
        "Please feel free to reach out if you have any questions or require any assistance.\n\n"
        "Regards,"
    )
    # Branded, table-based HTML matching the other HR email templates.
    # Inline styles and table layout provide better Outlook compatibility.
    html = f"""
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>{escape(subject)}</title>
    </head>
    <body style="margin:0;padding:0;background-color:#f3f5f7;font-family:Arial,Helvetica,sans-serif;color:#263238;">
        <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="border-collapse:collapse;background-color:#f3f5f7;">
            <tr><td align="center" style="padding:24px 12px;">
                <table role="presentation" width="640" border="0" cellpadding="0" cellspacing="0" style="width:100%;max-width:640px;border-collapse:collapse;background-color:#ffffff;">
                    <tr><td align="right" style="padding:22px 28px 12px 28px;">
                        <img src="https://hrmsknowcraftstorage.blob.core.windows.net/media/static/Knowcraft-Analytics.png" alt="Knowcraft Analytics" width="250" style="display:block;width:250px;max-width:100%;height:auto;border:0;outline:none;text-decoration:none;">
                    </td></tr>
                    <tr><td style="padding:0 28px;"><div style="height:3px;line-height:3px;background-color:#0b3a4a;font-size:1px;">&nbsp;</div></td></tr>
                    <tr><td align="center" style="padding:28px 28px 8px 28px;">
                        <p style="margin:0;color:#123d4b;font-size:24px;line-height:32px;font-weight:bold;">Joining Day Information</p>
                    </td></tr>
                    <tr><td style="padding:20px 36px 34px 36px;font-size:15px;line-height:1.7;color:#30383d;">
                        <p style="margin:0 0 16px 0;">Hi <strong>{escape(candidate_name)}</strong>,</p>
                        <p style="margin:0 0 16px 0;">We are pleased to share a few important details about your team and reporting structure. You will be a part of <strong>Mr. {escape(team_manager_name)}’s team</strong>, and <strong>{escape(reporting_manager_name)}</strong> will be your Reporting Manager.</p>
                        <p style="margin:0 0 16px 0;">All requests related to Attendance Regularization (AR), Leave applications, Comp Off, Claims, and other approvals in ZingHR will be reviewed and approved by your Reporting Manager.</p>
                        <table role="presentation" width="100%" border="0" cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin:20px 0;background-color:#f3f7f8;border-left:4px solid #0b3a4a;">
                            <tr><td style="padding:14px 18px;color:#123d4b;font-size:15px;line-height:1.5;"><strong>Designated Shift Timing</strong><br>{escape(shift_timing)}</td></tr>
                        </table>
                        <p style="margin:0 0 20px 0;">Please feel free to reach out if you have any questions or require any assistance.</p>
                        <p style="margin:0 0 4px 0;color:#555555;">Regards,</p>
                        <p style="margin:0;font-weight:bold;color:#263238;">Human Resources Team</p>
                        <p style="margin:4px 0 0 0;color:#647078;font-size:13px;">Knowcraft Analytics Private Limited.</p>
                    </td></tr>
                    <tr><td style="background:#f8fafc;padding:16px 24px;text-align:center;font-size:12px;line-height:1.5;color:#64748b;border-top:1px solid #e2e8f0;">&copy; 2026 Knowcraft Analytics Private Limited &bull; Confidential</td></tr>
                </table>
            </td></tr>
        </table>
    </body>
    </html>
    """

    raw_manager_emails = [manager["email"] for manager in resolved.values()]
    primary_to, recipient_emails = normalize_single_recipient_and_cc(
        candidate_email,
        raw_manager_emails,
        always_cc_hr=True,
    )
    resolved_to = primary_to or candidate_email
    send_attempted_at = timezone.now()
    send_email(
        to=resolved_to,
        cc=recipient_emails,
        subject=subject,
        text=text,
        template=html,
        use_default_cc=True,
        event="joining_day_manager_notification",
        email_type="candidate",
        candidate=application,
    )

    try:
        from onboarding.models import EmailLog

        email_log = EmailLog.objects.filter(
            candidate=application,
            event="joining_day_manager_notification",
            subject=subject,
            recipient_email=resolved_to,
            sent_at__gte=send_attempted_at,
        ).order_by("-sent_at").first()
    except DatabaseError:
        logger.exception(
            "Could not verify joining-day manager email delivery for application %s.",
            application.pk,
        )
        return False

    return bool(email_log and email_log.status == "sent")
