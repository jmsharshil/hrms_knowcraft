import logging
import requests
from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist

logger = logging.getLogger(__name__)

DEFAULT_LMS_BASE_URL = (
    "https://lmsknowcraft-atc7dfbkedbrhac4.centralindia-01.azurewebsites.net"
)

LMS_DEPARTMENT_MAP = {
    "hr and administration": "hr_and_administration",
    "hr_and_administration": "hr_and_administration",
    "it": "it",
    "information technology": "it",
    "information_technology": "it",
    "internal accounts": "internal_accounts",
    "internal_accounts": "internal_accounts",
    "investment banking": "investment_banking",
    "investment_banking": "investment_banking",
    "marketing": "marketing",
    "operations": "operations",
    "us accounts": "us_accounts",
    "us_accounts": "us_accounts",
    "us taxation": "us_taxation",
    "us_taxation": "us_taxation",
    "valuation": "valuation",
}

LMS_DESIGNATION_MAP = {
    "advanced analyst": "advanced_analyst",
    "advanced associate": "advanced_associate",
    "analyst": "analyst",
    "assistant manager": "assistant_manager",
    "associate": "associate",
    "associate manager": "associate_manager",
    "associate vice president": "associate_vice_president",
    "consultant": "consultant",
    "director": "director",
    "manager": "manager",
    "office manager": "office_manager",
    "peon": "peon",
    "president": "president",
    "senior analyst i": "senior_analyst_i",
    "senior analyst ii": "senior_analyst_ii",
    "senior associate": "senior_associate",
    "senior associate i": "senior_associate_i",
    "senior associate ii": "senior_associate_ii",
    "senior associate vice president": "senior_associate_vice_president",
    "senior manager": "senior_manager",
    "senior vice president": "senior_vice_president",
    "team lead": "team_lead",
    "vice president": "vice_president",
}


def _normalize_lms_choice(raw_value: str, mapping: dict[str, str]) -> str:
    cleaned = " ".join((raw_value or "").strip().lower().split())
    if not cleaned:
        return ""
    if cleaned in mapping:
        return mapping[cleaned]
    snake = cleaned.replace(" ", "_")
    return mapping.get(snake, snake)


def _get_lms_create_user_url() -> str:
    base_url = (getattr(settings, "LMS_BASE_URL", None) or DEFAULT_LMS_BASE_URL).strip().rstrip("/")
    return f"{base_url}/auth/users/"


def _split_candidate_name(full_name: str) -> tuple[str, str]:
    """Split a full name into (first_name, last_name)."""
    parts = (full_name or "").strip().split(None, 1)
    if not parts:
        return "", ""
    first_name = parts[0]
    last_name = parts[1] if len(parts) > 1 else ""
    return first_name, last_name


def create_lms_user(application) -> bool:
    """
    Create a user in the Knowcraft LMS on Day 0.

    Returns True on success (2xx) or if the user already exists (409),
    False otherwise. Never raises so callers won't block other Day 0 tasks.
    """
    if getattr(settings, "ONBOARDING_DEBUG_MINUTES", False):
        logger.info(
            "ONBOARDING_DEBUG_MINUTES is enabled. Skipping LMS user creation API call for %s.",
            getattr(application, "candidate_name", application.pk),
        )
        return True

    token = (getattr(settings, "LMS_AUTH_TOKEN", None) or "").strip()
    if not token:
        logger.warning(
            "LMS_AUTH_TOKEN is not configured. Skipping LMS user creation for %s.",
            getattr(application, "candidate_name", application.pk),
        )
        return False

    work_email = (getattr(application, "work_email", None) or "").strip()
    if not work_email:
        logger.info(
            "Work email missing for %s. Skipping LMS user creation.",
            getattr(application, "candidate_name", application.pk),
        )
        return False

    first_name, last_name = _split_candidate_name(
        getattr(application, "candidate_name", "")
    )

    try:
        onboarding_form = getattr(application, "onboarding_form", None)
    except ObjectDoesNotExist:
        onboarding_form = None

    job = getattr(application, "job", None)
    department = ""
    designation = ""
    if job:
        dept_obj = getattr(job, "department", None)
        desig_obj = getattr(job, "designation", None)
        department = (getattr(dept_obj, "name", None) or str(dept_obj or "")).strip()
        designation = (getattr(desig_obj, "name", None) or str(desig_obj or "")).strip()
    if not department and onboarding_form:
        department = (getattr(onboarding_form, "department", None) or "").strip()
    if not designation and onboarding_form:
        designation = (getattr(onboarding_form, "designation", None) or "").strip()

    mobile_number = (
        (getattr(onboarding_form, "contact_number", None) if onboarding_form else None)
        or getattr(application, "candidate_phone", None)
        or ""
    ).strip()

    joining_date_val = getattr(application, "joining_date", None)
    if hasattr(joining_date_val, "strftime"):
        joining_date_str = joining_date_val.strftime("%Y-%m-%d")
    else:
        joining_date_str = str(joining_date_val or "").strip()

    payload = {
        "email": work_email,
        "first_name": first_name,
        "last_name": last_name,
        "role": "crafter",
        # "department": _normalize_lms_choice(department, LMS_DEPARTMENT_MAP),
        # "designation": _normalize_lms_choice(designation, LMS_DESIGNATION_MAP),
        "mobile_number": mobile_number,
        "joining_date": joining_date_str,
    }

    if onboarding_form:
        gender = (getattr(onboarding_form, "gender", None) or "").strip().lower()
        if gender:
            payload["gender"] = gender

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    try:
        resp = requests.post(
            _get_lms_create_user_url(),
            json=payload,
            headers=headers,
            timeout=20,
        )
        if 200 <= resp.status_code < 300:
            logger.info(
                "Created LMS user for %s (%s). Status: %s",
                getattr(application, "candidate_name", ""),
                work_email,
                resp.status_code,
            )
            return True
        if resp.status_code == 409:
            logger.info(
                "LMS user already exists for %s (%s).",
                getattr(application, "candidate_name", ""),
                work_email,
            )
            return True
        logger.warning(
            "Failed to create LMS user for %s (%s). HTTP %s: %s",
            getattr(application, "candidate_name", ""),
            work_email,
            resp.status_code,
            resp.text[:500],
        )
        return False
    except Exception as exc:
        logger.exception(
            "Error creating LMS user for %s (%s): %s",
            getattr(application, "candidate_name", ""),
            work_email,
            exc,
        )
        return False
