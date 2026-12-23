import requests, json
from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from .engine import automation_engine
from django.db.models import Q
from django.utils import timezone
from onboarding.models import OfferDocument

ZOHO_SIGN_URL = "https://sign.zoho.in/api/v1"
_ZOHO_TOKEN_CACHE = {}


class ZohoSignDispatchError(RuntimeError):
    """Raised when an offer required to go through Zoho Sign cannot be dispatched."""


def get_access_token():
    import time

    cache_key = (
        getattr(settings, "ZOHO_REFRESH_TOKEN", None),
        getattr(settings, "ZOHO_CLIENT_ID", None),
        getattr(settings, "ZOHO_CLIENT_SECRET", None),
    )
    cached = _ZOHO_TOKEN_CACHE.get(cache_key)
    now = time.monotonic()
    if cached and cached[1] > now:
        return cached[0]

    url = "https://accounts.zoho.in/oauth/v2/token"
    data = {
        "refresh_token": settings.ZOHO_REFRESH_TOKEN,
        "client_id": settings.ZOHO_CLIENT_ID,
        "client_secret": settings.ZOHO_CLIENT_SECRET,
        "grant_type": "refresh_token"
    }
    resp = requests.post(url, data=data)
    try:
        data = resp.json()
    except:
        raise Exception("Non-JSON response: " + resp.text)

    if "access_token" not in data:
        raise Exception("Zoho OAuth Error: " + str(data))

    ttl = max(60, int(data.get("expires_in", 3600) or 3600) - 300)
    _ZOHO_TOKEN_CACHE[cache_key] = (data["access_token"], now + ttl)
    return data["access_token"]


def download_zoho_sign_pdf(request_id):
    """Download a PDF document for a Zoho Sign request."""
    if not request_id:
        raise ValueError("A Zoho Sign request ID is required.")

    access_token = get_access_token()
    response = requests.get(
        f"{ZOHO_SIGN_URL}/requests/"
        f"{requests.utils.quote(request_id, safe='')}/pdf",
        headers={"Authorization": f"Zoho-oauthtoken {access_token}"},
        timeout=60,
    )
    response.raise_for_status()
    pdf_content = response.content
    if not pdf_content.startswith(b"%PDF"):
        raise ValueError(
            f"Zoho Sign returned a non-PDF response for request {request_id}."
        )
    return pdf_content


def download_completed_sign_document(document_task):
    """Download the completed, signed PDF for a Zoho Sign request."""
    import logging

    from django.core.files.base import ContentFile
    from django.utils.text import slugify

    logger = logging.getLogger(__name__)
    if document_task.signed_file:
        return
    if not document_task.zoho_request_id:
        raise ValueError(
            f"Missing Zoho request ID for document {document_task.id}."
        )

    pdf_content = download_zoho_sign_pdf(document_task.zoho_request_id)
    candidate_name = slugify(document_task.job_application.candidate_name) or "candidate"
    filename = f"{candidate_name}-{document_task.doc_type.lower()}-signed.pdf"
    document_task.signed_file.save(filename, ContentFile(pdf_content), save=False)
    logger.info(
        "Saved signed Zoho document for application %s (%s).",
        document_task.job_application_id,
        document_task.doc_type,
    )

# def send_offer_letter(request):
#     # Example: get candidate data somehow (e.g. POST JSON)
#     candidate_email = request.POST["email"]
#     candidate_name = request.POST["name"]
#     # path to your offer letter PDF (could be generated or static)
#     file_path = "/media/offer_letter.pdf"

#     token = get_access_token()
#     headers = {"Authorization": f"Zoho-oauthtoken {token}"}

#     files = {"file": open(file_path, "rb")}
#     data = {
#         "requests": {
#             "request_name": "Offer Letter for " + candidate_name,
#             "actions": [
#                 {
#                     "recipient_email": candidate_email,
#                     "recipient_name": candidate_name,
#                     "action_type": "SIGN",
#                     "signing_order": 0
#                 }
#             ],
#             # you can set extra options:
#             "is_sequential": False,
#             "email_reminders": True,
#         }
#     }

#     # Send the request (upload + send for signature)
#     resp = requests.post(f"{ZOHO_SIGN_URL}/requests", headers=headers, files=files, data={"data": json.dumps(data)})
#     resp.raise_for_status()
#     return JsonResponse(resp.json())

# def create_template(template_name, pdf_path):
#     access_token = get_access_token()   # your OAuth helper
#     url = "https://sign.zoho.in/writer/api/v1/templates"
#     headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
#     files = {
#         "file": open(pdf_path, "rb")
#     }
#     data = {
#         "templates": {
#             "template_name": template_name,
#             "is_sequential": False,          # parallel signing (or True for sequential)
#             "email_reminders": True,
#             "reminder_period": 7,
#             # define roles/potential recipients if you want
#             "actions": [
#                 {
#                     "role": "candidate",
#                     "recipient_name": "",  # you can leave blank here and fill later
#                     "recipient_email": "",
#                     "action_type": "SIGN"
#                 }
#             ]
#         }
#     }
#     payload = {
#         "data": json.dumps(data)
#     }

#     resp = requests.post(url, headers=headers, files=files, data=payload)
#     resp.raise_for_status()
#     return resp.json()

# def send_offer_via_template(template_id, candidate_name, candidate_email, prefill=None):
#     """
#     prefill: optional dict e.g. {"field_text_data": {"CandidateName": "...", "JoiningDate": "..."},
#                                  "field_date_data": {...}, "field_boolean_data": {...}}
#     """
#     access_token = get_access_token()
#     url = f"https://sign.zoho.in/api/v1/templates/{template_id}/createdocument"
#     headers = {
#         "Authorization": f"Zoho-oauthtoken {access_token}"
#     }

#     data = {
#         "templates": {
#             "request_name": f"Offer Letter — {candidate_name}",
#             "actions": [
#                 {
#                     "recipient_name": candidate_name,
#                     "recipient_email": candidate_email,
#                     "action_type": "SIGN",
#                     # optionally role if your template uses roles
#                     "role": "candidate"
#                 }
#             ]
#         }
#     }

#     if prefill:
#         data["templates"]["field_data"] = prefill

#     payload = {
#         "data": json.dumps(data),
#         "is_quicksend": True
#     }

#     resp = requests.post(url, headers=headers, data=payload)
#     resp.raise_for_status()
#     return resp.json()

# ZOHO_SIGN_URL = "https://sign.zoho.in/api/v1"   # India DC

# def send_offer_letter_direct(candidate_name, candidate_email, pdf_path):
#     """
#     Sends an offer letter directly (no template) by uploading a PDF
#     and sending it for signature.
#     """
#     # Get OAuth token from your helper
#     access_token = get_access_token()

#     headers = {
#         "Authorization": f"Zoho-oauthtoken {access_token}"
#     }

#     # File upload
#     files = {
#         "file": open(pdf_path, "rb")
#     }

#     # Zoho requires "data" param as JSON string
#     payload = {
#         "data": json.dumps({
#             "requests": {
#                 "request_name": f"Offer Letter - {candidate_name}",
#                 "is_sequential": False,
#                 "email_reminders": True,
#                 "actions": [
#                     {
#                         "recipient_email": candidate_email,
#                         "recipient_name": candidate_name,
#                         "action_type": "SIGN",
#                         "signing_order": 1
#                     }
#                 ]
#             }
#         })
#     }

#     # Create & send signature request
#     resp = requests.post(
#         f"{ZOHO_SIGN_URL}/requests",
#         headers=headers,
#         files=files,
#         data=payload
#     )

#     # Raise exception if API error
#     resp.raise_for_status()

#     return resp.json()

# def send_draft_request(request_id):
#     access_token = get_access_token()
#     url = f"https://sign.zoho.in/api/v1/requests/{request_id}/submit?testing=true"

#     headers = {
#         "Authorization": f"Zoho-oauthtoken {access_token}",
#         "Content-Type": "application/x-www-form-urlencoded"
#     }

#     # This endpoint must be called with an EMPTY POST body
    
    
#     try:
#         resp = requests.post(url, headers=headers)
#         resp.raise_for_status()
#     except Exception:
#         print("Zoho Error:", resp.text)
#         raise

#     return resp.json()

# def send_offer_letter_doc(candidate_name, candidate_email, pdf_path):
#     # STEP 1 → upload & get draft
#     draft = send_offer_letter_direct(candidate_name, candidate_email, pdf_path)

#     request_id = draft["requests"]["request_id"]

#     # STEP 2 → convert DRAFT → SENT
#     sent_response = send_draft_request(request_id)

#     return {
#         "draft": draft,
#         "sent": sent_response
#     }

# ======================================================================
# [LEGACY] Legacy Offer Letter Helpers (Kept for backward compatibility)
# ======================================================================

def build_offer_prefill(candidate):
    """[LEGACY] Original offer prefill dictionary."""
    annexure = candidate.salary_annexure

    return {
        "field_text_data": {
            # Candidate Info
            "CandidateName": candidate.candidate_name,
            "CandidateAddress": getattr(candidate, "address", "") or "",
            "Designation": annexure.designation,
            "Department": candidate.job.mrf.department.name,
            "Location": candidate.job.mrf.location,
            "CTC": str(annexure.ctc_annual),

            # Annexure A
            "DateOfJoining": str(getattr(candidate, "date_of_joining", getattr(candidate, "joining_date", ""))),
            "ProbationPeriod": "3 Months",
            "NoticePeriodProbation": "15 Days",
            "NoticePeriodConfirmation": "30 Days",

            # Salary Annexure B
            "Basic_DA": str(annexure.basic_da),
            "BasketAllowances": str(annexure.basket_allowances),
            "HRA": str(annexure.hra),
            "MedicalAllowance": str(annexure.medical_allowance),
            "LeaveTravelAllowance": str(annexure.leave_travel_allowance),
            "TelephoneAllowance": str(annexure.telephone_internet_allowance),
            "BooksPeriodicals": str(annexure.books_periodicals),
            "UniformAllowance": str(annexure.uniform_allowance),
            "DriverSalary": str(annexure.driver_salary),
            "CarMaintenance": str(annexure.car_maintenance),
            "MealsAllowance": str(annexure.meals_allowance),
            "SpecialAllowance": str(annexure.special_allowance),
            "ChildrenEducation": str(annexure.children_education_allowance),
            "ConveyanceAllowance": str(annexure.conveyance_allowance),

            "EmployerPF": str(annexure.employer_pf),
            "EmployerInsurance": str(annexure.employer_insurance),
            "EmployerVariable": str(annexure.employer_variable_component),
            "EmployerGratuity": str(annexure.employer_gratuity),
            "EmployerESIC": str(annexure.employer_esic),
            "EmployerTotal": str(annexure.employer_total),

            "EmployeePF": str(annexure.employee_pf),
            "EmployeePT": str(annexure.employee_pt),
            "EmployeeESIC": str(annexure.employee_esic),
            "EmployeeTotal": str(annexure.employee_total),

            "GrossMonthly": str(annexure.gross_monthly),
            "NetMonthly": str(annexure.net_monthly),

            "Notes": annexure.notes or "",
        },

        "field_date_data": {
            "OfferDate": str(candidate.created_at.date()),
            "JoiningDate": str(getattr(candidate, "date_of_joining", getattr(candidate, "joining_date", ""))),
        }
    }

def send_offer_letter_autofill(template_id, candidate):
    """[LEGACY] Original template-based offer letter sender."""
    access_token = get_access_token()

    url = f"https://sign.zoho.in/api/v1/templates/{template_id}/createdocument"

    headers = {
        "Authorization": f"Zoho-oauthtoken {access_token}"
    }

    prefill = build_offer_prefill(candidate)

    payload = {
        "data": json.dumps({
            "templates": {
                "request_name": f"Offer Letter - {candidate.candidate_name}",

                "actions": [
                    {
                        "role": "candidate",
                        "recipient_name": candidate.candidate_name,
                        "recipient_email": getattr(candidate, "email", getattr(candidate, "candidate_email", "")),
                        "action_type": "SIGN"
                    }
                ],

                "field_data": prefill
            }
        }),
        "is_quicksend": True
    }

    resp = requests.post(url, headers=headers, data=payload)
    resp.raise_for_status()

    data = resp.json()

    request_id = data["requests"]["request_id"]
    document_ids = data["requests"].get("document_ids", [])
    document_id = document_ids[0].get("document_id") if document_ids else None

    # ✅ Create OfferDocument
    OfferDocument.objects.create(
        application=candidate,
        zoho_document_id=document_id,
        status="sent",
        sent_at=timezone.now(),
        raw_response=data
    )

    return data


# ======================================================================
# [V2 WORKFLOW] Auto-Generated Salary Annexure & Offer Letter
# Follows Workflow V2.xlsx, ANNEXURE.pdf, and Offer Letter - Archit Jindal.pdf
# ======================================================================

def _format_num_v2(val):
    if val is None:
        return "0"
    try:
        return f"{int(round(float(val))):,}"
    except (ValueError, TypeError):
        return str(val)

def _format_annexure_notes_summary(annexure, variant="offer", extra_data=None):
    """Build custom notes text for Zoho prefill while returning '' when uncustomized."""
    from .pdf_maker import resolve_annexure_notes

    resolved = resolve_annexure_notes(annexure=annexure, variant=variant, extra_data=extra_data)
    if not resolved.get("is_customized"):
        return ""
    lines = []
    if resolved.get("has_custom_main"):
        lines.extend(resolved.get("main_notes") or [])
    if resolved.get("extra_notes"):
        lines.extend(resolved.get("extra_notes") or [])
    if resolved.get("has_custom_fbp"):
        lines.extend(resolved.get("fbp_notes") or [])
    return "\n".join(line for line in lines if line)


def build_salary_annexure_v2_prefill(candidate, annexure=None):
    """
    [V2 WORKFLOW] Builds prefill field dictionary for Zoho Sign Salary Annexure template matching ANNEXURE.pdf.
    """
    if annexure is None:
        annexure = getattr(candidate, "salary_annexure", None)

    candidate_name = (getattr(candidate, "candidate_name", None) or "").strip() or "Candidate"
    designation = (annexure.designation if annexure and annexure.designation else None) or (
        candidate.job.designation.name if candidate.job and candidate.job.designation else "Associate"
    )
    department = ""
    try:
        department = candidate.job.department.name
    except Exception:
        pass

    from .pdf_maker import compute_offer_compensation

    effective_from = str(getattr(annexure, "effective_from", None) or candidate.joining_date or timezone.now().date())

    comp = compute_offer_compensation(annexure)
    basic_m, basic_a = comp["basic_m"], comp["basic_a"]
    fbp_m, fbp_a = comp["total_fbp_m"], comp["total_fbp_a"]
    gross_fixed_m, gross_fixed_a = comp["gross_m"], comp["gross_a"]

    emp_pf_m, emp_pf_a = comp["emp_pf_m"], comp["emp_pf_a"]
    emp_esic_m, emp_esic_a = comp["emp_esic_m"], comp["emp_esic_a"]
    stat_total_m, stat_total_a = comp["stat_b_m"], comp["stat_b_a"]
    total_fixed_m, total_fixed_a = comp["total_fixed_m"], comp["total_fixed_a"]

    ins_m, ins_a = comp["emp_ins_m"], comp["emp_ins_a"]
    var_m, var_a = comp["emp_var_m"], comp["emp_var_a"]
    grat_m, grat_a = comp["emp_grat_m"], comp["emp_grat_a"]
    var_total_m, var_total_a = comp["var_d_m"], comp["var_d_a"]

    ctc_m, ctc_a = comp["ctc_m"], comp["ctc_a"]

    hra_m, hra_a = comp["hra_m"], comp["hra_a"]
    child_edu_m, child_edu_a = comp["child_edu_m"], comp["child_edu_a"]
    internet_m, internet_a = comp["tel_m"], comp["tel_a"]
    lta_m, lta_a = comp["lta_m"], comp["lta_a"]
    meal_m, meal_a = comp["meal_m"], comp["meal_a"]
    conveyance_m, conveyance_a = comp["conveyance_m"], comp["conveyance_a"]
    self_edu_m, self_edu_a = comp["table1_self_edu_m"], comp["table1_self_edu_a"]
    total_fbp_m, total_fbp_a = comp["total_fbp_m"], comp["total_fbp_a"]

    return {
        "field_text_data": {
            "EmployeeName": candidate_name,
            "Designation": designation,
            "Department": department,
            "EffectiveFrom": effective_from,

            # Section A Fixed Pay
            "BasicSalaryMonthly": _format_num_v2(basic_m),
            "BasicSalaryAnnual": _format_num_v2(basic_a),
            "FBPMonthly": _format_num_v2(fbp_m),
            "FBPAnnual": _format_num_v2(fbp_a),
            "GrossFixedMonthly": _format_num_v2(gross_fixed_m),
            "GrossFixedAnnual": _format_num_v2(gross_fixed_a),

            # Section B Statutory Employer
            "EmployerPFMonthly": _format_num_v2(emp_pf_m),
            "EmployerPFAnnual": _format_num_v2(emp_pf_a),
            "EmployerESICMonthly": _format_num_v2(emp_esic_m),
            "EmployerESICAnnual": _format_num_v2(emp_esic_a),
            "TotalStatutoryMonthly": _format_num_v2(stat_total_m),
            "TotalStatutoryAnnual": _format_num_v2(stat_total_a),

            # Section C Total Fixed
            "TotalFixedMonthly": _format_num_v2(total_fixed_m),
            "TotalFixedAnnual": _format_num_v2(total_fixed_a),

            # Section D Variable Pay & Benefits
            "InsuranceMonthly": _format_num_v2(ins_m),
            "InsuranceAnnual": _format_num_v2(ins_a),
            "VariablePayMonthly": _format_num_v2(var_m),
            "VariablePayAnnual": _format_num_v2(var_a),
            "GratuityMonthly": _format_num_v2(grat_m),
            "GratuityAnnual": _format_num_v2(grat_a),
            "TotalVariableMonthly": _format_num_v2(var_total_m),
            "TotalVariableAnnual": _format_num_v2(var_total_a),

            # Total CTC E
            "CTCMonthly": _format_num_v2(ctc_m),
            "CTCAnnual": _format_num_v2(ctc_a),

            # Table I FBP
            "HRAMonthly": _format_num_v2(hra_m),
            "HRAAnnual": _format_num_v2(hra_a),
            "ChildrenEducationMonthly": _format_num_v2(child_edu_m),
            "ChildrenEducationAnnual": _format_num_v2(child_edu_a),
            "InternetAllowanceMonthly": _format_num_v2(internet_m),
            "InternetAllowanceAnnual": _format_num_v2(internet_a),
            "LeaveTravelAllowanceMonthly": _format_num_v2(lta_m),
            "LeaveTravelAllowanceAnnual": _format_num_v2(lta_a),
            "MealCouponMonthly": _format_num_v2(meal_m),
            "MealCouponAnnual": _format_num_v2(meal_a),
            "ConveyanceAllowanceMonthly": _format_num_v2(conveyance_m),
            "ConveyanceAllowanceAnnual": _format_num_v2(conveyance_a),
            "SelfEducationMonthly": _format_num_v2(self_edu_m),
            "SelfEducationAnnual": _format_num_v2(self_edu_a),
            "TotalFBPMonthly": _format_num_v2(total_fbp_m),
            "TotalFBPAnnual": _format_num_v2(total_fbp_a),
            "Notes": _format_annexure_notes_summary(annexure, variant="salary_annexure"),
        },
        "field_date_data": {
            "EffectiveFromDate": effective_from,
        }
    }

build_salary_annexure_prefill = build_salary_annexure_v2_prefill


_DEFAULT_BRANCH_ADDRESS = (
    "14th Floor, 1410, West Wing, Venus Stratum, Jhansi Ki Rani, "
    "B/H GSRTC Bus Stop, Nehrunagar, Ahmedabad, Gujarat, 380015, India"
)

_CITY_ALIASES = {
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "ahmedabad": "Ahmedabad",
    "indore": "Indore",
    "noida": "Noida",
    "chicago": "Chicago",
    "mumbai": "Mumbai",
    "pune": "Pune",
    "bengaluru": "Bengaluru",
    "bangalore": "Bengaluru",
    "hyderabad": "Hyderabad",
    "chennai": "Chennai",
    "delhi": "Delhi",
    "new delhi": "New Delhi",
    "kolkata": "Kolkata",
    "jaipur": "Jaipur",
    "surat": "Surat",
    "vadodara": "Vadodara",
    "gandhinagar": "Gandhinagar",
}


def _extract_city_from_branch_override(override_clean):
    """Extract canonical city/office location from a passed branch_address override."""
    import re

    lowered = override_clean.lower()
    if lowered in _CITY_ALIASES:
        return _CITY_ALIASES[lowered]

    # Match longest aliases first (e.g. "new delhi" before "delhi")
    for alias in sorted(_CITY_ALIASES.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(alias)}\b", lowered):
            return _CITY_ALIASES[alias]

    # Check active DB InterviewLocation city names if available
    try:
        from slots.models import InterviewLocation

        for db_city in InterviewLocation.objects.filter(is_active=True).values_list("city", flat=True).distinct():
            city_str = str(db_city or "").strip()
            if city_str and re.search(rf"\b{re.escape(city_str.lower())}\b", lowered):
                return city_str
    except Exception:
        pass

    return override_clean


def resolve_branch_location(candidate, branch_address_override=None):
    """ 
    Resolve `(city_display, branch_address)` for a candidate from MRF/Job location
    matched against `slots.models.InterviewLocation`.
    When `branch_address_override` is passed (e.g. during offer re-dispatch), derive
    the office location from it and never fall back to a stale MRF/default branch.
    """
    import re
    from slots.models import InterviewLocation

    override_clean = (branch_address_override or "").strip()
    if override_clean:
        city_from_override = _extract_city_from_branch_override(override_clean)
        looks_like_location_name = (
            "," not in override_clean
            and not any(ch.isdigit() for ch in override_clean)
            and len(override_clean.split()) <= 3
        )
        if looks_like_location_name:
            try:
                qs = InterviewLocation.objects.filter(is_active=True)
                city_matches = qs.filter(city__iexact=city_from_override).order_by("-name", "-is_default", "created_at")
                loc_obj = (
                    city_matches.filter(name__icontains="Knowcraft Analytics Private Limited").first()
                    or city_matches.first()
                )
                if loc_obj and loc_obj.full_address:
                    formatted = re.sub(r",\s*", ", ", loc_obj.full_address.strip())
                    return city_from_override, formatted
            except Exception:
                pass
        return city_from_override, override_clean

    raw_loc = ""
    try:
        raw_loc = candidate.job.mrf.location or candidate.job.location or ""
    except Exception:
        raw_loc = ""

    # Take first concrete city if comma-separated (e.g. "AHMEDABAD,INDORE")
    tokens = [t.strip() for t in str(raw_loc).split(",") if t.strip()]
    first_token = next((t for t in tokens if "anywhere" not in t.lower()), tokens[0] if tokens else "")
    city_key = first_token.lower()
    if not first_token or "anywhere" in city_key:
        city_display = "Ahmedabad"
    else:
        city_display = _CITY_ALIASES.get(city_key, first_token.title())

    # Look up active corporate office address in InterviewLocation
    try:
        qs = InterviewLocation.objects.filter(is_active=True)
        # Prefer official company rows ("Knowcraft Analytics Private Limited") over generic test rows
        city_matches = qs.filter(city__iexact=city_display).order_by("-name", "-is_default", "created_at")
        loc_obj = (
            city_matches.filter(name__icontains="Knowcraft Analytics Private Limited").first()
            or city_matches.first()
            or qs.filter(is_default=True).first()
        )
        if loc_obj and loc_obj.full_address:
            formatted = re.sub(r",\s*", ", ", loc_obj.full_address.strip())
            return city_display, formatted
    except Exception:
        pass

    return city_display, _DEFAULT_BRANCH_ADDRESS


def build_offer_letter_v2_prefill(
    candidate,
    annexure=None,
    reconfirmed_joining_date=None,
    branch_address=None,
    extra_data=None,
):
    """
    [V2 WORKFLOW] Builds prefill field dictionary for Zoho Sign Offer Letter template matching Offer Letter - Archit Jindal.pdf.
    Includes Annexure A (probation rules: US Taxation: 6m, other: 3m; notice periods) and Annexure B breakdown.
    Applies optional editable overrides from `extra_data` / OfferDocument `offer_fields`.
    """
    from .pdf_maker import (
        _apply_offer_salary_overrides,
        _is_us_offer_variant,
        compute_offer_compensation,
    )

    if annexure is None:
        annexure = getattr(candidate, "salary_annexure", None)

    overrides = extra_data if isinstance(extra_data, dict) else {}
    effective_annexure = _apply_offer_salary_overrides(annexure, overrides)

    candidate_name = (
        overrides.get("candidate_name") or getattr(candidate, "candidate_name", None) or ""
    ).strip() or "Candidate"
    designation = (
        overrides.get("designation")
        or (effective_annexure.designation if effective_annexure and effective_annexure.designation else None)
        or (candidate.job.designation.name if candidate.job and candidate.job.designation else "Associate")
    )

    department = overrides.get("department")
    if department is None:
        department = getattr(effective_annexure, "department", None) or ""
    if not department:
        try:
            department = candidate.job.department.name
        except Exception:
            department = ""

    effective_branch = branch_address or overrides.get("branch_address") or overrides.get("registered_office_address")
    location, resolved_branch_address = resolve_branch_location(candidate, effective_branch)
    if overrides.get("branch_location"):
        location = str(overrides["branch_location"]).strip()
    if overrides.get("registered_office_address"):
        resolved_branch_address = str(overrides["registered_office_address"]).strip()

    # Address
    address = str(
        overrides.get("candidate_address") if "candidate_address" in overrides else (overrides.get("address") or "")
    ).strip()
    if not address:
        try:
            onboarding_form = getattr(candidate, "onboarding_form", None)
            if onboarding_form and onboarding_form.current_address:
                address = onboarding_form.current_address.strip()
        except Exception:
            pass
    if not address:
        address = (
            getattr(candidate, "location", None) or getattr(candidate, "address", None) or ""
        ).strip() or "India"

    # Dates
    today_date = timezone.now().date()
    today_str = overrides.get("offer_date") or today_date.strftime("%B %d, %Y")

    joining_date_obj = reconfirmed_joining_date or overrides.get("joining_date") or candidate.joining_date or today_date
    if isinstance(joining_date_obj, str):
        try:
            from datetime import datetime
            joining_date_obj = datetime.strptime(joining_date_obj, "%Y-%m-%d").date()
        except Exception:
            pass
    joining_date_str = joining_date_obj.strftime("%B %d, %Y") if hasattr(joining_date_obj, "strftime") else str(joining_date_obj)

    # Probation rule from Workflow V2.xlsx + Final Offer Letter_*.docx:
    # US Taxation / US Accounts: 6 months, General departments: 3 months
    team_raw = getattr(candidate, "team", "") or ""
    explicit_variant = str(overrides.get("variant") or "").strip().lower()
    if explicit_variant in ("us_accounts", "us_taxation", "us"):
        is_us = True
    elif explicit_variant in ("general", "standard"):
        is_us = False
    else:
        is_us = _is_us_offer_variant(department, team_raw, designation)

    from .pdf_maker import resolve_notice_periods, resolve_probation_period
    default_prob_period, default_prob_words = resolve_probation_period(department, team_raw)
    probation_period = overrides.get("probation_period") or default_prob_period
    probation_words = overrides.get("probation_words") or (
        "6 (six) months" if "6" in str(probation_period) else default_prob_words
    )
    notice_probation, notice_confirmation = resolve_notice_periods(
        candidate=candidate,
        overrides=overrides,
    )
    reporting_time = overrides.get("reporting_time") or "10:30 AM"

    comp = compute_offer_compensation(effective_annexure)
    basic_m, basic_a = comp["basic_m"], comp["basic_a"]
    hra_m, hra_a = comp["hra_m"], comp["hra_a"]
    med_m, med_a = comp["med_m"], comp["med_a"]
    lta_m, lta_a = comp["lta_m"], comp["lta_a"]
    tel_m, tel_a = comp["tel_m"], comp["tel_a"]
    books_m, books_a = comp["books_m"], comp["books_a"]
    uniform_m, uniform_a = comp["uniform_m"], comp["uniform_a"]
    driver_m, driver_a = comp["driver_m"], comp["driver_a"]
    car_m, car_a = comp["car_m"], comp["car_a"]
    meal_m, meal_a = comp["meal_m"], comp["meal_a"]
    special_m, special_a = comp["special_m"], comp["special_a"]
    child_edu_m, child_edu_a = comp["child_edu_m"], comp["child_edu_a"]
    conveyance_m, conveyance_a = comp["conveyance_m"], comp["conveyance_a"]
    basket_m, basket_a = comp["basket_m"], comp["basket_a"]
    gross_m, gross_a = comp["gross_m"], comp["gross_a"]
    emp_pf_m, emp_pf_a = comp["emp_pf_m"], comp["emp_pf_a"]
    emp_ins_m, emp_ins_a = comp["emp_ins_m"], comp["emp_ins_a"]
    emp_var_m, emp_var_a = comp["emp_var_m"], comp["emp_var_a"]
    emp_grat_m, emp_grat_a = comp["emp_grat_m"], comp["emp_grat_a"]
    emp_esic_m, emp_esic_a = comp["emp_esic_m"], comp["emp_esic_a"]
    emp_total_m, emp_total_a = comp["emp_total_m"], comp["emp_total_a"]
    ctc_m, ctc_a = comp["ctc_m"], comp["ctc_a"]
    stat_b_m = comp.get("stat_b_m", emp_pf_m + emp_esic_m)
    stat_b_a = comp.get("stat_b_a", emp_pf_a + emp_esic_a)
    total_fixed_m = comp.get("total_fixed_m", gross_m + stat_b_m)
    total_fixed_a = comp.get("total_fixed_a", gross_a + stat_b_a)
    var_d_m = comp.get("var_d_m", emp_ins_m + emp_var_m + emp_grat_m)
    var_d_a = comp.get("var_d_a", emp_ins_a + emp_var_a + emp_grat_a)
    self_edu_m = comp.get("table1_self_edu_m", comp.get("self_edu_m", special_m + books_m))
    self_edu_a = comp.get("table1_self_edu_a", comp.get("self_edu_a", self_edu_m * 12))
    total_fbp_m = comp.get("total_fbp_m", basket_m)
    total_fbp_a = comp.get("total_fbp_a", basket_a)
    ee_pt_m, ee_pt_a = comp["ee_pt_m"], comp["ee_pt_a"]
    ee_pf_m, ee_pf_a = comp["ee_pf_m"], comp["ee_pf_a"]
    ee_esic_m, ee_esic_a = comp["ee_esic_m"], comp["ee_esic_a"]
    ee_total_m, ee_total_a = comp["ee_total_m"], comp["ee_total_a"]
    net_m, net_a = comp["net_m"], comp["net_a"]

    # Combined designation + department matching Final Offer Letter_*.docx
    designation_department = f"{designation}, {department}" if department else designation

    return {
        "field_text_data": {
            # Candidate Info — names match exported Zoho Offer Letter template
            "CandidateName": candidate_name,
            "CandidateAddress": address,
            "Designation": designation,
            "DesignationDepartment": designation_department,
            "Department": department,
            "department": department,  # lowercase field in exported template
            "Location": location,
            "BranchAddress": resolved_branch_address,
            "CTC": _format_num_v2(ctc_a),
            "OfferDate": today_str,
            "JoiningDate": joining_date_str,
            "DateOfJoining": joining_date_str,  # alias used in template

            # Annexure A
            "RegisteredOfficeAddress": resolved_branch_address,
            "ProbationPeriod": probation_period,
            "ProbationWords": probation_words,
            "NoticePeriodProbation": notice_probation,
            "NoticePeriodConfirmation": notice_confirmation,
            "ReportingTime": reporting_time,

            # Salary Annexure B - Monthly & Annual
            "Basic_DA": _format_num_v2(basic_m),
            "Basic_DA_Annual": _format_num_v2(basic_a),
            "BasketAllowances": _format_num_v2(basket_m),
            "BasketAllowances_Annual": _format_num_v2(basket_a),
            "HRA": _format_num_v2(hra_m),
            "HRA_Annual": _format_num_v2(hra_a),
            "MedicalAllowance": _format_num_v2(med_m),
            "MedicalAllowance_Annual": _format_num_v2(med_a),
            "LeaveTravelAllowance": _format_num_v2(lta_m),
            "LeaveTravelAllowance_Annual": _format_num_v2(lta_a),
            "TelephoneAllowance": _format_num_v2(tel_m),
            "TelephoneAllowance_Annual": _format_num_v2(tel_a),
            "BooksPeriodicals": _format_num_v2(books_m),
            "BooksPeriodicals_Annual": _format_num_v2(books_a),
            "UniformAllowance": _format_num_v2(uniform_m),
            "UniformAllowance_Annual": _format_num_v2(uniform_a),
            "DriverSalary": _format_num_v2(driver_m),
            "DriverSalary_Annual": _format_num_v2(driver_a),
            "CarMaintenance": _format_num_v2(car_m),
            "CarMaintenance_Annual": _format_num_v2(car_a),
            "MealsAllowance": _format_num_v2(meal_m),
            "MealsAllowance_Annual": _format_num_v2(meal_a),
            "SpecialAllowance": _format_num_v2(special_m),
            "SpecialAllowance_Annual": _format_num_v2(special_a),
            "ChildrenEducation": _format_num_v2(child_edu_m),
            "ChildrenEducation_Annual": _format_num_v2(child_edu_a),
            "ConveyanceAllowance": _format_num_v2(conveyance_m),
            "ConveyanceAllowance_Annual": _format_num_v2(conveyance_a),

            "GrossMonthly": _format_num_v2(gross_m),
            "GrossAnnual": _format_num_v2(gross_a),

            "EmployerPF": _format_num_v2(emp_pf_m),
            "EmployerPF_Annual": _format_num_v2(emp_pf_a),
            "EmployerInsurance": _format_num_v2(emp_ins_m),
            "EmployerInsurance_Annual": _format_num_v2(emp_ins_a),
            "EmployerVariable": _format_num_v2(emp_var_m),
            "EmployerVariable_Annual": _format_num_v2(emp_var_a),
            "EmployerGratuity": _format_num_v2(emp_grat_m),
            "EmployerGratuity_Annual": _format_num_v2(emp_grat_a),
            "EmployerESIC": _format_num_v2(emp_esic_m),
            "EmployerESIC_Annual": _format_num_v2(emp_esic_a),
            "EmployerStatTotal": _format_num_v2(stat_b_m),
            "EmployerStatTotal_Annual": _format_num_v2(stat_b_a),
            "TotalFixedMonthly": _format_num_v2(total_fixed_m),
            "TotalFixedAnnual": _format_num_v2(total_fixed_a),
            "EmployerTotal": _format_num_v2(emp_total_m),
            "EmployerTotal_Annual": _format_num_v2(emp_total_a),
            "VariableBenefitsTotal": _format_num_v2(var_d_m),
            "VariableBenefitsTotal_Annual": _format_num_v2(var_d_a),
            "SelfEducationAllowance": _format_num_v2(self_edu_m),
            "SelfEducationAllowance_Annual": _format_num_v2(self_edu_a),
            "TotalFBP": _format_num_v2(total_fbp_m),
            "TotalFBP_Annual": _format_num_v2(total_fbp_a),

            "CTCMonthly": _format_num_v2(ctc_m),
            "CTCAnnual": _format_num_v2(ctc_a),

            "EmployeePT": _format_num_v2(ee_pt_m),
            "EmployeePT_Annual": _format_num_v2(ee_pt_a),
            "EmployeePF": _format_num_v2(ee_pf_m),
            "EmployeePF_Annual": _format_num_v2(ee_pf_a),
            "EmployeeESIC": _format_num_v2(ee_esic_m),
            "EmployeeESIC_Annual": _format_num_v2(ee_esic_a),
            "EmployeeTotal": _format_num_v2(ee_total_m),
            "EmployeeTotal_Annual": _format_num_v2(ee_total_a),

            "NetMonthly": _format_num_v2(net_m),
            "NetAnnual": _format_num_v2(net_a),

            "Notes": _format_annexure_notes_summary(effective_annexure, variant="offer", extra_data=overrides),
        },
        "field_date_data": {
            # Zoho date fields expect YYYY-MM-DD
            "OfferDate": today_date.isoformat() if hasattr(today_date, "isoformat") else str(today_date),
            "JoiningDate": joining_date_obj.isoformat() if hasattr(joining_date_obj, "isoformat") else str(joining_date_obj),
            "DateOfJoining": joining_date_obj.isoformat() if hasattr(joining_date_obj, "isoformat") else str(joining_date_obj),
        }
    }


_ZOHO_DATE_FORMAT_MAP = {
    "dd MMM yyyy": "%d %b %Y",
    "MMM dd yyyy": "%b %d %Y",
    "dd/MM/yyyy": "%d/%m/%Y",
    "MM/dd/yyyy": "%m/%d/%Y",
    "dd-MM-yyyy": "%d-%m-%Y",
    "yyyy-MM-dd": "%Y-%m-%d",
}


def _format_zoho_date(raw_date, zoho_fmt):
    """Format an ISO/date value into the Zoho template field's expected date_format."""
    from datetime import datetime

    if hasattr(raw_date, "strftime"):
        dt = raw_date
    else:
        raw_str = str(raw_date or "").strip()
        try:
            dt = datetime.strptime(raw_str[:10], "%Y-%m-%d").date()
        except ValueError:
            return raw_str
    return dt.strftime(_ZOHO_DATE_FORMAT_MAP.get(zoho_fmt, "%d/%m/%Y"))


def _norm_zoho_key(value):
    """Normalize Unicode ligatures (e.g. 'OﬀerDate' -> 'OfferDate') for Zoho field lookup."""
    import unicodedata
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _map_prefill_to_template_fields(tpl_data, prefill, label_fallbacks=None):
    """
    Map logical prefill keys onto each template field's actual `field_label`
    (which Zoho Sign `createdocument` keys on) and format date fields per `date_format`.
    """
    doc_fields = tpl_data.get("document_fields", [])
    if not doc_fields:
        return prefill

    text_src = prefill.get("field_text_data", {})
    date_src = prefill.get("field_date_data", {})
    text_lookup = {
        **{_norm_zoho_key(k): v for k, v in text_src.items()},
        **{_norm_zoho_key(k).lower(): v for k, v in text_src.items()},
    }
    date_lookup = {
        **{_norm_zoho_key(k): v for k, v in date_src.items()},
        **{_norm_zoho_key(k).lower(): v for k, v in date_src.items()},
    }
    fallbacks = {_norm_zoho_key(k): v for k, v in (label_fallbacks or {}).items()}

    mapped_text = {}
    mapped_date = {}

    for df in doc_fields:
        for fld in df.get("fields", []):
            label = fld.get("field_label") or ""
            if not label:
                continue

            norm_label = _norm_zoho_key(label)
            fname = _norm_zoho_key(fld.get("field_name"))
            cat = fld.get("field_category")
            lookup_name = fname or fallbacks.get(norm_label, "")

            if cat == "datefield":
                raw_val = (
                    date_lookup.get(lookup_name)
                    or date_lookup.get(lookup_name.lower())
                    or date_lookup.get(norm_label)
                    or date_lookup.get(norm_label.lower())
                )
                if not raw_val and fld.get("is_mandatory"):
                    raw_val = timezone.now().date()
                if raw_val:
                    mapped_date[label] = _format_zoho_date(raw_val, fld.get("date_format", ""))
            elif cat == "textfield":
                val = text_lookup.get(lookup_name)
                if val is None and lookup_name:
                    val = text_lookup.get(lookup_name.lower())
                if val is None:
                    val = text_lookup.get(norm_label) or text_lookup.get(norm_label.lower())
                if val is None and fld.get("is_mandatory"):
                    val = ""
                if val is not None:
                    mapped_text[label] = val

    return {"field_text_data": mapped_text, "field_date_data": mapped_date}


def _build_template_actions(tpl_data, candidate, recipient_email, role_overrides=None):
    """
    Build the `actions` payload from a Zoho Sign template, binding Candidate
    while preserving additional roles (e.g. HR signatory) and signing order.
    """
    tpl_actions = tpl_data.get("actions", [])
    overrides = {k.lower(): v for k, v in (role_overrides or {}).items()}
    candidate_name = (getattr(candidate, "candidate_name", None) or "").strip() or "Candidate"
    clean_recipient_email = (recipient_email or "").strip()
    if not tpl_actions:
        return [
            {
                "role": "candidate",
                "recipient_name": candidate_name,
                "recipient_email": clean_recipient_email,
                "action_type": "SIGN",
                "signing_order": 1,
            }
        ]

    has_explicit_candidate_role = any(
        "candidate" in (act.get("role") or "").lower()
        or (act.get("role") or "").lower() == "r2"
        or "employee" in (act.get("role") or "").lower()
        for act in tpl_actions
    )
    candidate_assigned = False

    actions = []
    for idx, tpl_act in enumerate(tpl_actions, start=1):
        role = tpl_act.get("role") or "candidate"
        role_lower = role.lower()
        is_explicit_candidate = (
            "candidate" in role_lower
            or role_lower == "r2"
            or "employee" in role_lower
        )
        is_hr_or_company_slot = (
            "hr" in role_lower
            or "company" in role_lower
            or "authorized" in role_lower
            or "signatory" in role_lower
            or "employer" in role_lower
            or role_lower == "r1"
        )
        is_candidate_slot = is_explicit_candidate or (
            not has_explicit_candidate_role
            and not candidate_assigned
            and not is_hr_or_company_slot
            and (len(tpl_actions) == 1 or not tpl_act.get("recipient_email"))
        )
        entry = {
            "role": role,
            "action_type": tpl_act.get("action_type", "SIGN"),
            "signing_order": tpl_act.get("signing_order", idx),
            "verify_recipient": tpl_act.get("verify_recipient", False),
        }
        if tpl_act.get("action_id"):
            entry["action_id"] = tpl_act["action_id"]

        if role_lower in overrides:
            name_ov, email_ov = overrides[role_lower]
            entry["recipient_name"] = name_ov
            entry["recipient_email"] = email_ov
        elif is_candidate_slot:
            candidate_assigned = True
            entry["recipient_name"] = candidate_name
            entry["recipient_email"] = clean_recipient_email
        else:
            entry["recipient_name"] = tpl_act.get("recipient_name") or "HR Manager"
            entry["recipient_email"] = tpl_act.get("recipient_email") or getattr(settings, "DEFAULT_FROM_EMAIL", "")
        actions.append(entry)
    return actions


def _create_zoho_template_document(
    template_id,
    candidate,
    recipient_email,
    request_name,
    prefill,
    is_quicksend=True,
    notes=None,
    label_fallbacks=None,
    role_overrides=None,
):
    """Fetch a Zoho Sign template, map prefill fields/actions, and call createdocument."""
    access_token = get_access_token()
    headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}

    tpl_resp = requests.get(f"{ZOHO_SIGN_URL}/templates/{template_id}", headers=headers, timeout=15)
    if tpl_resp.status_code != 200:
        raise ValueError(f"Failed to fetch template {template_id} (HTTP {tpl_resp.status_code}): {tpl_resp.text[:300]}")

    tpl_data = tpl_resp.json().get("templates", {})
    mapped_prefill = _map_prefill_to_template_fields(tpl_data, prefill, label_fallbacks=label_fallbacks)
    actions = _build_template_actions(tpl_data, candidate, recipient_email, role_overrides=role_overrides)

    templates_body = {
        "request_name": request_name,
        "actions": actions,
        "field_data": mapped_prefill,
    }
    if notes:
        templates_body["notes"] = notes

    payload = {
        "data": json.dumps({"templates": templates_body}),
        "is_quicksend": is_quicksend,
    }
    url = f"{ZOHO_SIGN_URL}/templates/{template_id}/createdocument"
    post_resp = requests.post(url, headers=headers, data=payload, timeout=30)
    if post_resp.status_code >= 400:
        raise ValueError(f"Zoho createdocument HTTP {post_resp.status_code}: {post_resp.text[:500]}")
    return post_resp.json()


def send_salary_annexure_v2_zoho(candidate, annexure=None):
    """
    [V2 WORKFLOW] Auto-generates Salary Annexure using Zoho Sign template (or PDF maker fallback).
    Attaches the generated document to candidate.documents.salary_annexure.
    Returns: dict with status, mode, and details.
    """
    import logging
    from django.core.files.base import ContentFile
    from django.utils.text import slugify
    from onboarding.models import JobApplicationDocument
    from .pdf_maker import generate_salary_annexure_pdf

    logger = logging.getLogger(__name__)

    if annexure is None:
        annexure = getattr(candidate, "salary_annexure", None)

    if not annexure:
        raise ValueError(f"No SalaryAnnexure record found for candidate {candidate.candidate_name}.")

    docs, _ = JobApplicationDocument.objects.get_or_create(job_application=candidate)
    template_id = getattr(settings, "ZOHO_SALARY_ANNEXURE_TEMPLATE_ID", None)
    candidate_slug = slugify(candidate.candidate_name) or "candidate"

    # DISABLED: Zoho Sign template dispatch for Salary Annexure is disabled.
    # Use pdf_maker (local) to generate the annexure PDF instead.
    # To re-enable, uncomment the block below and ensure the template fields match.
    #
    # if template_id:
    #     try:
    #         prefill = build_salary_annexure_v2_prefill(candidate, annexure)
    #         resp_data = _create_zoho_template_document(
    #             template_id=template_id,
    #             candidate=candidate,
    #             recipient_email=candidate.candidate_email or "candidate@knowcraftanalytics.com",
    #             request_name=f"Salary Annexure - {candidate.candidate_name}",
    #             prefill=prefill,
    #             is_quicksend=False,
    #         )
    #         req_id = resp_data.get("requests", {}).get("request_id")
    #         if req_id:
    #             pdf_bytes = download_zoho_sign_pdf(req_id)
    #             filename = f"{candidate_slug}-salary-annexure.pdf"
    #             docs.salary_annexure.save(filename, ContentFile(pdf_bytes), save=True)
    #             logger.info("Auto-generated Salary Annexure via Zoho template for %s", candidate.candidate_name)
    #             return {
    #                 "status": "success",
    #                 "mode": "zoho_template",
    #                 "request_id": req_id,
    #                 "file_url": docs.salary_annexure.url if docs.salary_annexure else None,
    #             }
    #     except Exception as e:
    #         logger.warning(
    #             "Zoho Sign template generation for Salary Annexure failed or offline (%s). Using local PDF generator.",
    #             e,
    #         )

    # High-fidelity PDF Generator (matching ANNEXURE.pdf)
    filename, pdf_bytes, _ = generate_salary_annexure_pdf(annexure)
    docs.salary_annexure.save(f"{candidate_slug}-salary-annexure.pdf", ContentFile(pdf_bytes), save=True)
    logger.info("Auto-generated Salary Annexure PDF locally for %s", candidate.candidate_name)

    return {
        "status": "success",
        "mode": "pdf_maker",
        "file_url": docs.salary_annexure.url if docs.salary_annexure else None,
    }

send_salary_annexure_zoho = send_salary_annexure_v2_zoho


_ZOHO_SIGNATURE_FIELD_TYPE_ID = "1890000000000177"
_ZOHO_DATE_FIELD_TYPE_ID = "1890000000000187"
_DEFAULT_HR_SIGNATORY_NAME = "Nikita Kulabker"
_DEFAULT_HR_SIGNATORY_EMAIL = "nkulabker@knowcraft.in"

STATUTORY_DUAL_SIGNER_TYPES = {"SA", "NDA", "BOND"}
STATUTORY_SINGLE_SIGNER_TYPES = {"ISMS_1", "ISMS_2"}
STATUTORY_DIRECT_DOC_TYPES = STATUTORY_DUAL_SIGNER_TYPES | STATUTORY_SINGLE_SIGNER_TYPES
_STATUTORY_REQUEST_LABELS = {
    "SA": "Service Agreement",
    "NDA": "Non-Disclosure Agreement",
    "BOND": "Employment Bond",
    "ISMS_1": "IT Acceptable Usage Policy",
    "ISMS_2": "ISMS Summary Policy",
}


def _has_zoho_oauth_config():
    """Return True when Zoho Sign OAuth settings are present for direct API dispatch."""
    return bool(
        (getattr(settings, "ZOHO_REFRESH_TOKEN", None) or "").strip()
        and (getattr(settings, "ZOHO_CLIENT_ID", None) or "").strip()
        and (getattr(settings, "ZOHO_CLIENT_SECRET", None) or "").strip()
    )


def _extract_offer_signature_field_rects(pdf_bytes):
    """
    Locate HR Signature, Candidate Signature, and Sign Date coordinates on the
    generated Offer Letter PDF (Page 2 by default). ONLY the final acceptance page
    fields are used — per-page candidate signatures have been moved to statutory
    eSign documents (SA/NDA/BOND/ISMS).
    """
    sig_w, sig_h = 105, 20
    date_w_px, date_h_px = 90, 14
    rects = {
        "page_no": 1,
        "hr_sig": {"x_coord": 71, "y_coord": 324, "abs_width": sig_w, "abs_height": sig_h},
        "cand_sig": {"x_coord": 71, "y_coord": 462, "abs_width": sig_w, "abs_height": sig_h},
        "sign_date": {"x_coord": 105, "y_coord": 516, "abs_width": date_w_px, "abs_height": date_h_px},
    }
    try:
        import io
        import pdfplumber

        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page_idx, page in enumerate(pdf.pages):
                page_text = page.extract_text() or ""
                if "Accepted and agreed to by" not in page_text and "Authorized Signatory" not in page_text:
                    continue

                rects["page_no"] = page_idx
                words = page.extract_words() or []
                underlines = sorted(
                    [
                        w for w in words
                        if len(w.get("text", "")) >= 8 and set(w.get("text", "")) == {"_"}
                    ],
                    key=lambda w: w["top"],
                )
                if len(underlines) >= 2:
                    hr_line, cand_line = underlines[0], underlines[1]
                    hr_above = [
                        w for w in words
                        if (hr_line["top"] - 80) <= w["top"] < (hr_line["top"] - 4)
                    ]
                    hr_anchor_bottom = max((w["bottom"] for w in hr_above), default=0)
                    hr_y = int(round(hr_line["top"] - 17))
                    if hr_anchor_bottom:
                        hr_y = max(int(round(hr_anchor_bottom + 4)), hr_y)

                    cand_above = [
                        w for w in words
                        if (hr_line["bottom"] + 4) < w["top"] < (cand_line["top"] - 4)
                    ]
                    cand_anchor_bottom = max((w["bottom"] for w in cand_above), default=0)
                    cand_y = int(round(cand_line["top"] - 17))
                    if cand_anchor_bottom:
                        cand_y = max(int(round(cand_anchor_bottom + 4)), cand_y)

                    rects["hr_sig"] = {
                        "x_coord": max(40, int(round(hr_line["x0"]))),
                        "y_coord": max(40, hr_y),
                        "abs_width": sig_w,
                        "abs_height": sig_h,
                    }
                    rects["cand_sig"] = {
                        "x_coord": max(40, int(round(cand_line["x0"]))),
                        "y_coord": max(40, cand_y),
                        "abs_width": sig_w,
                        "abs_height": sig_h,
                    }
                cand_top_bound = underlines[1]["top"] if len(underlines) >= 2 else 0
                date_words = [
                    w for w in words
                    if w.get("text") == "Date:" and w["top"] >= cand_top_bound
                ]
                if date_words:
                    date_w = date_words[0]
                    rects["sign_date"] = {
                        "x_coord": int(round(date_w["x1"] + 5)),
                        "y_coord": max(40, int(round(date_w["top"] - 1))),
                        "abs_width": date_w_px,
                        "abs_height": date_h_px,
                    }
                break
    except Exception:
        pass
    return rects


def _resolve_offer_signatory_and_settings(
    headers, candidate, recipient_email, template_id=None, role_overrides=None
):
    """
    Resolve sequential signing actions (HR Signatory -> Candidate) plus expiration
    and reminder settings, reading signatory defaults from template_id if available.
    """
    default_actions = [
        {
            "role": "HR",
            "recipient_name": _DEFAULT_HR_SIGNATORY_NAME,
            "recipient_email": _DEFAULT_HR_SIGNATORY_EMAIL,
            "action_type": "SIGN",
            "signing_order": 1,
            "verify_recipient": False,
        },
        {
            "role": "Candidate",
            "recipient_name": (getattr(candidate, "candidate_name", None) or "").strip() or "Candidate",
            "recipient_email": recipient_email,
            "action_type": "SIGN",
            "signing_order": 2,
            "verify_recipient": False,
        },
    ]
    expiration_days = 7
    reminder_period = 1
    tpl_actions = default_actions

    if template_id:
        try:
            tpl_resp = requests.get(f"{ZOHO_SIGN_URL}/templates/{template_id}", headers=headers, timeout=15)
            if tpl_resp.status_code == 200:
                tpl_data = tpl_resp.json().get("templates", {})
                if tpl_data.get("actions"):
                    tpl_actions = tpl_data["actions"]
                expiration_days = tpl_data.get("expiration_days") or expiration_days
                reminder_period = tpl_data.get("reminder_period") or reminder_period
        except Exception:
            pass

    built_actions = _build_template_actions(
        {"actions": tpl_actions},
        candidate,
        recipient_email,
        role_overrides=role_overrides,
    )
    cleaned_actions = []
    hr_orders = set()
    for act in built_actions:
        role_lower = (act.get("role") or "").lower()
        is_candidate_role = (
            "candidate" in role_lower
            or role_lower == "r2"
            or "employee" in role_lower
            or (act.get("recipient_email") or "").strip().lower() == (recipient_email or "").strip().lower()
        )
        if not is_candidate_role and (act.get("action_type") or "SIGN").upper() == "SIGN":
            hr_orders.add(act.get("signing_order"))
        cleaned_actions.append({k: v for k, v in act.items() if k not in ("action_id", "role")})

    return cleaned_actions, hr_orders, expiration_days, reminder_period


def _build_zoho_signature_field(action_id, doc_id, page_no, rect, label):
    """Build a Zoho Sign Signature image widget payload."""
    return {
        "field_type_id": _ZOHO_SIGNATURE_FIELD_TYPE_ID,
        "field_category": "image",
        "field_type_name": "Signature",
        "field_label": label,
        "field_name": label,
        "is_mandatory": True,
        "is_draggable": True,
        "is_resizable": True,
        "page_no": page_no,
        "document_id": doc_id,
        "action_id": action_id,
        **rect,
    }


def _build_zoho_date_field(action_id, doc_id, page_no, rect, label="Sign Date"):
    """Build a Zoho Sign Date widget payload using Asia/Kolkata and dd MMM yyyy."""
    return {
        "field_type_id": _ZOHO_DATE_FIELD_TYPE_ID,
        "field_category": "datefield",
        "field_type_name": "Date",
        "field_label": label,
        "field_name": label,
        "is_mandatory": True,
        "date_format": "dd MMM yyyy",
        "time_zone": "Asia/Kolkata",
        "page_no": page_no,
        "document_id": doc_id,
        "action_id": action_id,
        **rect,
        "text_property": {
            "font_size": 11,
            "font_color": "000000",
            "font": "Arial",
            "alignment": "LEFT",
            "is_bold": False,
            "is_italic": False,
            "is_underline": False,
        },
    }


def _build_offer_zoho_action_fields(action_id, doc_id, rects, is_hr):
    """Build Zoho Sign signature/date widgets for an HR or Candidate signing action.
    Only the final acceptance page fields are used (per-page candidate signatures
    are now handled exclusively by statutory eSign documents).
    """
    page_no = rects.get("page_no", 1)
    if is_hr:
        return [
            _build_zoho_signature_field(action_id, doc_id, page_no, rects["hr_sig"], "HR Signature")
        ]

    return [
        _build_zoho_signature_field(action_id, doc_id, page_no, rects["cand_sig"], "Candidate Signature"),
        _build_zoho_date_field(action_id, doc_id, page_no, rects["sign_date"], "Sign Date"),
    ]


def _upload_pdf_attach_fields_and_submit(
    headers,
    filename,
    pdf_bytes,
    request_name,
    actions,
    build_fields_fn,
    expiration_days=7,
    reminder_period=1,
    notes=None,
    is_quicksend=True,
):
    """
    Shared 3-step Zoho Sign direct PDF workflow:
      1) POST /requests to upload PDF and create actions
      2) PUT /requests/{id} to attach positioned signature/date fields
      3) POST /requests/{id}/submit (if is_quicksend=True), cleaning up draft on failure
    """
    request_body = {
        "request_name": request_name,
        "is_sequential": True,
        "expiration_days": expiration_days,
        "email_reminders": True,
        "reminder_period": reminder_period,
        "actions": actions,
    }
    if notes:
        request_body["notes"] = notes

    create_resp = requests.post(
        f"{ZOHO_SIGN_URL}/requests",
        headers=headers,
        files={"file": (filename, pdf_bytes, "application/pdf")},
        data={"data": json.dumps({"requests": request_body})},
        timeout=45,
    )
    if create_resp.status_code >= 400:
        raise ValueError(f"Zoho create request HTTP {create_resp.status_code}: {create_resp.text[:500]}")

    create_data = create_resp.json()
    req_obj = create_data.get("requests") or {}
    request_id = req_obj.get("request_id")
    doc_ids = req_obj.get("document_ids") or []
    doc_id = doc_ids[0].get("document_id") if doc_ids else None
    created_actions = sorted(req_obj.get("actions") or [], key=lambda a: a.get("signing_order") or 99)
    if not request_id or not doc_id or not created_actions:
        raise ValueError(f"Unexpected Zoho create request response: {create_resp.text[:500]}")

    try:
        updated_actions = []
        for act in created_actions:
            act_entry = {
                "action_id": act["action_id"],
                "recipient_name": act.get("recipient_name", ""),
                "recipient_email": act.get("recipient_email", ""),
                "action_type": act.get("action_type", "SIGN"),
                "signing_order": act.get("signing_order", 1),
            }
            if (act.get("action_type") or "SIGN").upper() == "SIGN":
                fields = build_fields_fn(act, doc_id)
                if fields:
                    act_entry["fields"] = fields
            updated_actions.append(act_entry)

        put_resp = requests.put(
            f"{ZOHO_SIGN_URL}/requests/{request_id}",
            headers=headers,
            data={
                "data": json.dumps(
                    {
                        "requests": {
                            "request_name": request_name,
                            "actions": updated_actions,
                        }
                    }
                )
            },
            timeout=30,
        )
        if put_resp.status_code >= 400:
            raise ValueError(f"Zoho update fields HTTP {put_resp.status_code}: {put_resp.text[:500]}")

        final_data = put_resp.json()
        if final_data.get("code") not in (None, 0):
            raise ValueError(f"Zoho update fields error: {put_resp.text[:500]}")

        if is_quicksend:
            submit_resp = requests.post(
                f"{ZOHO_SIGN_URL}/requests/{request_id}/submit",
                headers=headers,
                timeout=30,
            )
            if submit_resp.status_code >= 400:
                raise ValueError(f"Zoho submit HTTP {submit_resp.status_code}: {submit_resp.text[:500]}")
            submit_data = submit_resp.json()
            if submit_data.get("code") not in (None, 0):
                raise ValueError(f"Zoho submit error: {submit_resp.text[:500]}")
            return submit_data

        return final_data
    except Exception:
        try:
            requests.put(f"{ZOHO_SIGN_URL}/requests/{request_id}/delete", headers=headers, timeout=15)
        except Exception:
            pass
        raise


def _create_zoho_offer_pdf_request(
    candidate,
    annexure=None,
    reconfirmed_joining_date=None,
    branch_address=None,
    recipient_email="",
    request_name="",
    is_quicksend=True,
    notes=None,
    template_id=None,
    role_overrides=None,
    extra_data=None,
):
    """
    Render the Knowcraft Offer Letter PDF directly and upload it via Zoho Sign
    POST /requests -> PUT /requests/{id} (Signature & Sign Date widgets) -> /submit.
    This avoids Zoho Sign template {{TF:PF:...}} white-box masking and clipping.
    """
    from .pdf_maker import generate_offer_letter_pdf

    filename, pdf_bytes, _ = generate_offer_letter_pdf(
        candidate,
        annexure,
        reconfirmed_joining_date,
        branch_address=branch_address,
        for_esign=True,
        extra_data=extra_data,
    )
    rects = _extract_offer_signature_field_rects(pdf_bytes)

    access_token = get_access_token()
    headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}

    actions, hr_orders, expiration_days, reminder_period = _resolve_offer_signatory_and_settings(
        headers=headers,
        candidate=candidate,
        recipient_email=recipient_email,
        template_id=template_id,
        role_overrides=role_overrides,
    )

    return _upload_pdf_attach_fields_and_submit(
        headers=headers,
        filename=filename,
        pdf_bytes=pdf_bytes,
        request_name=request_name,
        actions=actions,
        build_fields_fn=lambda act, doc_id: _build_offer_zoho_action_fields(
            act["action_id"], doc_id, rects, is_hr=(act.get("signing_order") in hr_orders)
        ),
        expiration_days=expiration_days,
        reminder_period=reminder_period,
        notes=notes,
        is_quicksend=is_quicksend,
    )


def resolve_offer_template_id(candidate, extra_data=None):
    """Return US Accounts or General Zoho Sign Offer Letter template ID for a candidate."""
    general_id = (getattr(settings, "ZOHO_OFFER_LETTER_TEMPLATE_ID", None) or "").strip() or None
    us_id = (getattr(settings, "ZOHO_OFFER_LETTER_US_TEMPLATE_ID", None) or "").strip() or None
    if not us_id:
        return general_id

    if isinstance(extra_data, dict):
        explicit_variant = str(extra_data.get("variant") or "").strip().lower()
        if explicit_variant in ("us_accounts", "us_taxation", "us"):
            return us_id
        if explicit_variant in ("general", "standard"):
            return general_id

    from .pdf_maker import _is_us_offer_variant

    department = (extra_data.get("department") if isinstance(extra_data, dict) else None) or ""
    designation = (extra_data.get("designation") if isinstance(extra_data, dict) else None) or ""
    if not department:
        try:
            department = getattr(candidate.job.department, "name", "") or ""
        except Exception:
            pass
    if not designation:
        try:
            designation = getattr(candidate.job.designation, "name", "") or ""
        except Exception:
            pass
    team_raw = getattr(candidate, "team", "") or ""
    if _is_us_offer_variant(department, team_raw, designation):
        return us_id
    return general_id


def send_offer_letter_v2_zoho(
    candidate,
    reconfirmed_joining_date=None,
    is_quicksend=True,
    role_overrides=None,
    branch_address=None,
    zoho_only=False,
    extra_data=None,
    offer_doc=None,
):
    """
    [V2 WORKFLOW] Auto-generates and sends Offer Letter via Zoho Sign direct PDF upload (or PDF maker fallback).
    Applies probation rules (US Taxation: 6m, other: 3m), reconfirmed joining date, and Remuneration Annexure B.
    Supports optional `offer_doc` (versioned OfferDocument draft) and full `extra_data` field overrides.
    Updates candidate status to 'offer_sent' and logs OfferDocument.
    Returns: dict with status, mode, and details.
    """
    import logging
    from django.core.files.base import ContentFile
    from django.utils.text import slugify
    from .pdf_maker import generate_offer_letter_pdf

    logger = logging.getLogger(__name__)

    annexure = getattr(candidate, "salary_annexure", None)
    merged_extra = {}
    if offer_doc is not None and isinstance(getattr(offer_doc, "offer_fields", None), dict):
        merged_extra.update(offer_doc.offer_fields)
    if isinstance(extra_data, dict):
        merged_extra.update(extra_data)

    effective_extra = merged_extra or None
    template_id = resolve_offer_template_id(candidate, extra_data=effective_extra)
    has_zoho_creds = _has_zoho_oauth_config()
    candidate_display_name = (
        (merged_extra.get("candidate_name") or getattr(candidate, "candidate_name", None) or "").strip()
        or "Candidate"
    )
    candidate_slug = slugify(candidate_display_name) or "candidate"
    recipient_email = (
        merged_extra.get("candidate_email")
        or getattr(candidate, "candidate_email", None)
        or getattr(candidate, "email", None)
        or ""
    ).strip()

    if zoho_only and not has_zoho_creds:
        raise ZohoSignDispatchError("Zoho Sign credentials are not configured.")
    if zoho_only and not recipient_email:
        raise ZohoSignDispatchError("Candidate email is required to send the offer through Zoho Sign.")

    effective_joining = reconfirmed_joining_date or merged_extra.get("joining_date")
    if effective_joining:
        candidate.joining_date = effective_joining
        candidate.save(update_fields=["joining_date"])

    effective_branch = branch_address or merged_extra.get("branch_address")

    def _get_or_init_offer_doc():
        if offer_doc is not None:
            return offer_doc
        existing = OfferDocument.objects.filter(application=candidate).order_by("-created_at").first()
        if existing is not None:
            existing_status = (getattr(existing, "status", None) or "").lower()
            existing_zoho_id = (getattr(existing, "zoho_document_id", None) or "").strip()
            # Preserve prior sent/signed/declined/expired/cancelled/completed records in history;
            # only reuse an unfinished local draft or failed attempt without a Zoho doc ID.
            if existing_status in {"draft", "failed"} and not existing_zoho_id:
                return existing
            next_ver = (getattr(existing, "version", 1) or 1) + 1
            new_doc = OfferDocument(application=candidate)
            new_doc.version = next_ver
            new_doc.is_latest = True
            return new_doc
        new_doc = OfferDocument(application=candidate)
        new_doc.version = 1
        new_doc.is_latest = True
        return new_doc

    # 1. Dispatch rendered Offer Letter PDF directly to Zoho Sign (zero white-box template artifacts)
    if has_zoho_creds and recipient_email:
        try:
            resp_data = _create_zoho_offer_pdf_request(
                candidate=candidate,
                annexure=annexure,
                reconfirmed_joining_date=effective_joining,
                branch_address=effective_branch,
                recipient_email=recipient_email,
                request_name=f"Offer Letter - {candidate_display_name}",
                is_quicksend=is_quicksend,
                notes=(
                    f"Dear {candidate_display_name},\n\n"
                    f"Congratulations! Please review and sign your formal Offer Letter from Knowcraft Analytics.\n\n"
                    f"Regards,\nTeam HR"
                ),
                template_id=template_id,
                role_overrides=role_overrides,
                extra_data=effective_extra,
            )
            request_id = resp_data.get("requests", {}).get("request_id")
            doc_ids = resp_data.get("requests", {}).get("document_ids", [])
            doc_id = doc_ids[0].get("document_id") if doc_ids else None
            if zoho_only and (not request_id or not doc_id):
                raise ZohoSignDispatchError(
                    "Zoho Sign did not return the offer request and document IDs."
                )

            target_offer_doc = _get_or_init_offer_doc()
            target_offer_doc.zoho_document_id = doc_id
            target_offer_doc.status = "sent" if is_quicksend else "draft"
            target_offer_doc.sent_at = timezone.now()
            target_offer_doc.raw_response = resp_data
            target_offer_doc.is_latest = True
            if effective_extra:
                target_offer_doc.offer_fields = {
                    **(getattr(target_offer_doc, "offer_fields", None) or {}),
                    **effective_extra,
                }

            if request_id:
                try:
                    pdf_bytes = download_zoho_sign_pdf(request_id)
                    target_offer_doc.signed_file.save(f"{candidate_slug}-offer-letter-sent.pdf", ContentFile(pdf_bytes), save=False)
                except Exception:
                    pass

            target_offer_doc.save()
            try:
                OfferDocument.objects.filter(application=candidate, is_latest=True).exclude(
                    pk=getattr(target_offer_doc, "pk", None)
                ).update(is_latest=False)
            except Exception:
                pass
            ok, reason = automation_engine(candidate, candidate.status, "offer_sent")
            if not ok and candidate.status != "offer_sent":
                logger.warning(
                    "Offer dispatched via Zoho Sign for %s, but stage transition to 'offer_sent' failed: %s",
                    candidate_display_name,
                    reason,
                )
            logger.info("Auto-generated and sent Offer Letter via Zoho Sign PDF upload for %s", candidate_display_name)

            return {
                "status": "success",
                "mode": "zoho_pdf",
                "request_id": request_id,
                "document_id": doc_id,
                "offer_document_id": str(target_offer_doc.id),
                "version": getattr(target_offer_doc, "version", 1),
            }
        except ZohoSignDispatchError:
            raise
        except Exception as e:
            if zoho_only:
                logger.warning("Zoho Sign offer dispatch failed (%s). Local PDF fallback is disabled.", e)
                raise ZohoSignDispatchError(
                    f"Offer letter could not be dispatched through Zoho Sign: {e}"
                ) from e
            logger.warning(
                "Zoho Sign createdocument failed or offline (%s). Falling back to local PDF generation.",
                e,
            )

    if zoho_only:
        raise ZohoSignDispatchError("Offer letter could not be dispatched through Zoho Sign.")

    # 2. High-fidelity PDF Generator (matching Offer Letter - Archit Jindal.pdf)
    filename, pdf_bytes, _ = generate_offer_letter_pdf(
        candidate,
        annexure,
        effective_joining,
        branch_address=effective_branch,
        extra_data=effective_extra,
    )
    target_offer_doc = _get_or_init_offer_doc()
    target_offer_doc.status = "sent"
    target_offer_doc.sent_at = timezone.now()
    target_offer_doc.is_latest = True
    if effective_extra:
        target_offer_doc.offer_fields = {
            **(getattr(target_offer_doc, "offer_fields", None) or {}),
            **effective_extra,
        }
    target_offer_doc.signed_file.save(f"{candidate_slug}-offer-letter.pdf", ContentFile(pdf_bytes), save=False)
    target_offer_doc.save()
    try:
        OfferDocument.objects.filter(application=candidate, is_latest=True).exclude(
            pk=getattr(target_offer_doc, "pk", None)
        ).update(is_latest=False)
    except Exception:
        pass

    automation_engine(candidate, candidate.status, "offer_sent")
    logger.info("Auto-generated Offer Letter locally for %s", candidate.candidate_name)

    return {
        "status": "success",
        "mode": "pdf_maker",
        "offer_document_id": str(target_offer_doc.id),
        "version": getattr(target_offer_doc, "version", 1),
        "file_url": target_offer_doc.signed_file.url if target_offer_doc.signed_file else None,
    }

send_offer_letter_zoho = send_offer_letter_v2_zoho


@csrf_exempt
def zoho_sign_webhook(request):

    # Only accept POST
    if request.method != "POST":
        return JsonResponse({"status": "method_not_allowed"}, status=405)

    # -------------------------------------------------------
    # Parse payload: Zoho Sign may send as raw JSON *or* as
    # application/x-www-form-urlencoded with JSON in form
    # fields ("requests", "notifications", etc.).
    # -------------------------------------------------------
    payload = None
    content_type = request.content_type or ""

    try:
        # 1️⃣  Try raw JSON body first
        if "application/json" in content_type:
            payload = json.loads(request.body.decode("utf-8"))
        else:
            # 2️⃣  Form-encoded: reassemble from individual form fields
            #     Zoho posts fields like  requests={...}&notifications={...}
            if request.POST:
                payload = {}
                for key in request.POST:
                    value = request.POST[key]
                    try:
                        payload[key] = json.loads(value)
                    except (json.JSONDecodeError, TypeError):
                        payload[key] = value

            # 3️⃣  Fallback: try parsing the raw body as JSON anyway
            if not payload:
                payload = json.loads(request.body.decode("utf-8"))

    except Exception as e:
        print(f"Zoho Webhook parse error: {e} | body={request.body[:500]}")
        return JsonResponse({"status": "bad_request", "error": str(e)}, status=400)

    if not payload:
        print("Zoho Webhook: empty payload")
        return JsonResponse({"status": "bad_request", "error": "empty payload"}, status=400)

    print("Zoho Webhook Payload:", payload)

    event_type = payload.get("notifications", {}).get("operation_type")
    request_data = payload.get("requests", {})

    request_id = request_data.get("request_id")
    document_status = request_data.get("request_status")

    # Access document_id from the first item in document_ids list if present
    document_ids = request_data.get("document_ids", [])
    document_id = document_ids[0].get("document_id") if document_ids else None

    print(f"Zoho Event: {event_type} | Request: {request_id} | Document: {document_id} | Status: {document_status}")

    doc = None
    doc_type = None
    try:
        from onboarding.models import DocumentEsignTask
        # Prefer matching by document_id, fallback to request_id
        if document_id:
            doc = (
                OfferDocument.objects.select_related("application")
                .filter(zoho_document_id=document_id)
                .first()
            )
            if doc is not None:
                doc_type = "OfferDocument"
            else:
                doc = (
                    DocumentEsignTask.objects.select_related("job_application")
                    .filter(zoho_document_id=document_id)
                    .first()
                )
                if doc is not None:
                    doc_type = "DocumentEsignTask"

        if not doc and request_id:
            doc = (
                DocumentEsignTask.objects.select_related("job_application")
                .filter(zoho_request_id=request_id)
                .first()
            )
            if doc is not None:
                doc_type = "DocumentEsignTask"

        if not doc:
            raise Exception("No document found")
            
    except Exception as e:
        print(f"Zoho Webhook: no document found for document_id={document_id}, request_id={request_id}, Error: {e}")
        return JsonResponse({"status": "not_found"})

    application = doc.application if doc_type == 'OfferDocument' else doc.job_application

    # -------------------------
    # EVENT MAPPING
    # -------------------------

    if event_type == "RequestViewed":
        doc.status = "viewed"
        if doc_type == 'DocumentEsignTask':
            doc.viewed_at = timezone.now()

    elif event_type == "RequestSigningSuccess":
        doc.status = "signed"
        doc.signed_at = timezone.now()

    elif event_type == "RequestCompleted":
        doc.status = "completed"
        doc.completed_at = timezone.now()
        
        if doc_type == 'OfferDocument':
            application.offer_accepted_date = doc.completed_at.date()
            application.save()

            # 🎉 OFFER ACCEPTED
            ok,reason = automation_engine(application,application.status,'offer_accepted')
            if ok:
                doc.save()
                return JsonResponse({"status": "ok"})
            else:
                return JsonResponse({"error":reason})
        
        elif doc_type == 'DocumentEsignTask':
            try:
                download_completed_sign_document(doc)
            except Exception:
                import logging

                logging.getLogger(__name__).exception(
                    "Failed to download signed Zoho document for request %s.",
                    doc.zoho_request_id,
                )
                return JsonResponse(
                    {"status": "signed_document_download_failed"},
                    status=502,
                )

            # Persist undertaking sign-off flag (as per summary)
            if getattr(doc, 'doc_type', None) == 'UNDERTAKING':
                application.is_undertaking_signoff_completed = True
                application.save(update_fields=['is_undertaking_signoff_completed'])
                print(f"Undertaking signoff completed for {application.candidate_name}")

    elif event_type == "RequestRejected":
        doc.status = "declined"
        reason = payload.get("notifications", {}).get("reason")
        print(f"Extracted Reason: {reason}")
        
        if doc_type == 'OfferDocument':
            application.offer_decline_reason = reason
            application.save(update_fields=['offer_decline_reason'])
            
            # Save decline reason in the latest ApprovalNote payload
            from onboarding.models import ApprovalNote
            latest_note = ApprovalNote.objects.filter(candidate=application).order_by('-created_at').first()
            if latest_note and isinstance(latest_note.payload, dict):
                latest_note.payload["offer_decline_reason"] = reason
                latest_note.save(update_fields=['payload'])

            ok,reason = automation_engine(application,application.status,'offer_rejected')
            if ok:
                doc.save()
                return JsonResponse({"status": "ok"})
            else:
                return JsonResponse({"error":reason})
        else:
            doc.decline_reason = reason

    elif event_type == "RequestExpired":
        doc.status = "expired"

    doc.save()

    return JsonResponse({"status": "ok"})

def send_to_zoho_sign(candidate, file_stream, filename,other_signers=[]):
    import os

    access_token = get_access_token()

    url = "https://sign.zoho.in/api/v1/requests"

    headers = {
        "Authorization": f"Zoho-oauthtoken {access_token}"
    }

    actions = []
    if candidate.job and candidate.job.is_private:
        actions = [
            {
                "recipient_name": "Nikita Kulabker",
                "recipient_email": "nkulabker@knowcraft.in",
                "action_type": "SIGN",
                "signing_order": 1  # sequential signing
            },
            {
                "recipient_name": candidate.candidate_name,
                "recipient_email": candidate.candidate_email,
                "action_type": "SIGN",
                "signing_order": 2
            },
        ]
    else:
        actions = [
            {
                "recipient_name": "Nikita Kulabker",
                "recipient_email": "nkulabker@knowcraft.in",
                "action_type": "SIGN",
                "signing_order": 1  # sequential signing
            },
            {
                "recipient_name": candidate.candidate_name,
                "recipient_email": candidate.candidate_email,
                "action_type": "SIGN",
                "signing_order": 2
            },
            {
                "recipient_name": "Hr",
                "recipient_email": "hr@knowcraft.in",
                "action_type": "VIEW",
                "signing_order": 3  # sequential signing
            }
        ]

    # Add other authorized signers (signing order sequentially)
    for idx, signer in enumerate(other_signers, start=4):
        actions.append({
            "recipient_name": signer["name"],
            "recipient_email": signer["email"],
            "action_type": "SIGN",
            "signing_order": idx  # sequential signing
        })

    feedback = aggregate_details_from_feedback(candidate)
    bond_section = ""
    if feedback.get("bond") and str(feedback.get("bond")).lower() not in ['no','na','n/a','-','not applicable']:
        bond_section = """
<br><br>
<b>Bond:</b><br>
There will be a twelve-month (12 months) bond, which would be applicable from the Date of Joining.
"""
    
    bond_section_html = bond_section.replace('\n', '<br>')
    note_message = f"""
Hi {candidate.candidate_name},<br>

We are pleased to offer you the position of {candidate.job.mrf.designation.name} 
in the {candidate.job.mrf.department.name} team at Knowcraft Analytics Private Limited.<br>

Please find your Offer Letter (PDF) attached. It includes details about your compensation, 
benefits, and terms of employment.<br>

Kindly share the signed Offer Letter along with the last page mentioning the compensation package within 48 Hours. 
After this date, the offer will be automatically revoked.<br>

<b>General Policies:</b><br>
• 24 earned leaves per year<br>
• 10–11 national holidays<br>
• Background verification will be conducted by a third party as per company policy<br>
{bond_section_html}<br>

<b>Work Mode:</b> {feedback.get('work_mode') or 'Work From Office'}<br>
<b>Date of Joining:</b> {candidate.joining_date.strftime('%d-%m-%Y') if candidate.joining_date else ''} 
(Reporting time: 10:30 AM)<br>
<b>Office Address:</b> {feedback.get('preferred_location') or candidate.job.mrf.location}<br>

We look forward to welcoming you to the Knowcraft team.<br>
Please let us know if you have any questions.<br>

Warm Regards,<br>
Team – HR<br>
Knowcraft Analytics Private Limited.
"""

    payload = {
        "data": json.dumps({
            "requests": {
                "request_name": f"Offer Letter - {candidate.candidate_name}",
                "is_sequential": True,  # True → signers sign in order
                "actions": actions,
                "notes":note_message
            }
        })
    }


    files = {
        "file": (filename, file_stream, "application/pdf")
    }
    try:
        response = requests.post(url, headers=headers, data=payload, files=files)

        data = response.json()
        print("data:",data)
        request_id = data["requests"]["request_id"]
        document_ids = data["requests"].get("document_ids", [])
        document_id = document_ids[0].get("document_id") if document_ids else None
        
        print("data:",data)

        # ✅ Create OfferDocument
        offer= OfferDocument.objects.create(
            application=candidate,
            zoho_document_id=document_id,
            status="sent",
            sent_at=timezone.now(),
            raw_response=data
        )
        if offer:
            automation_engine(candidate,candidate.status,'offer_sent')
            # send_offer_letter_email(candidate)

        return data

    except requests.exceptions.RequestException as e:
        print("HTTP request failed:", e)

    except KeyError:
        print("Unexpected Zoho response:", response.text)

    except Exception as e:
        print("Unable to send the offer letter:",e)

def process_offer_letter(application_document):
    file_field = application_document.created_offer_letter

    if not file_field:
        return

    application = application_document.job_application

    if OfferDocument.objects.filter(application=application).exists():
        return

    with file_field.open("rb") as f:
        filename = file_field.name.split("/")[-1]
        send_to_zoho_sign(application, f, filename)

def aggregate_details_from_feedback(job_application):
    feedbacks = job_application.interview_feedbacks.all()

    result = {
        # ---- Common fields ----
        "notice_period": None,
        "current_ctc": None,
        "expected_ctc": None,
        "remarks": None,
        "bond": None,
        "work_mode": None,
        "preferred_location": None
    }

    for fb in feedbacks:
        # ---- Common fields (first non-null wins) ----
        result["notice_period"] = result["notice_period"] or fb.notice_period
        result["current_ctc"] = result["current_ctc"] or fb.current_ctc
        result["expected_ctc"] = result["expected_ctc"] or fb.expected_ctc
        result["remarks"] = result["remarks"] or fb.comments
        result["bond"] = result["bond"] or fb.bond
        result["work_mode"] = result["work_mode"] or fb.work_mode
        result["preferred_location"] = result['preferred_location'] or fb.preferred_location

    return result

def send_offer_letter_email(candidate):
    from .sender import send_email,send_text
    from .cc_rules import normalize_single_recipient_and_cc
    from django.template import Template, Context
    bond_section = ""
    feedback = aggregate_details_from_feedback(candidate)
    if feedback.get("bond") and str(feedback.get("bond")).lower() not in ['no','na','n/a','-','not applicable']:
        bond_section = """
        <p><b>Bond:</b></p>
        <p>
        There will be a twelve-month (12 months) bond, which would be applicable 
        from the Date of Joining.
        </p>
        """

    # ---------------- HTML Template ----------------
    html_template = """
    <html>
    <body style="margin:0;padding:0;background-color:#f4f4f7;font-family:Arial,Helvetica,sans-serif;">
        <table align="center" border="0" cellpadding="0" cellspacing="0" width="100%" style="max-width:620px;margin:0 auto;background-color:#f4f4f7;">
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
                                <h2 style="margin:0 0 24px 0;color:#1f2937;font-size:26px;font-weight:600;">Offer of Employment</h2>
                                
                                <p style="margin:0 0 18px 0;">Hi {{candidate_name}},</p>
                                
                                <p style="margin:0 0 18px 0;">
                                    We are pleased to offer you the position of <strong>{{designation}}</strong> and we believe that your knowledge, skills, 
                                    and experience would be an ideal fit for our <strong>{{department}}</strong> team.
                                </p>
                                
                                <p style="margin:0 0 18px 0;">
                                    We hope you will enjoy your role and make a significant contribution to the overall success of Knowcraft Analytics Private Limited.
                                </p>
                                
                                <p style="margin:0 0 22px 0;">
                                    Please find the <strong>Offer Letter (PDF)</strong> attached to this email. It contains important details about your compensation, 
                                    benefits, and the terms and conditions of your employment.
                                </p>
                                
                                <p style="margin:0 0 22px 0;">
                                    On acceptance of the offer, kindly send us the <strong>signed Offer Letter</strong> along with the last page mentioning the compensation package 
                                    by <strong style="color:#1f2937;">{{acceptance_deadline}}</strong>. After this date, the offer shall be automatically revoked.
                                </p>
                                
                                <!-- Policies Section -->
                                <h3 style="margin:28px 0 14px 0;color:#1f2937;font-size:18px;font-weight:600;">General Policies</h3>
                                
                                <p style="margin:0 0 8px 0;"><strong>Leave:</strong></p>
                                <ul style="margin:0 0 18px 0;padding-left:22px;">
                                    <li>We provide 24 earned leaves in a year.</li>
                                    <li>10–11 national holidays.</li>
                                </ul>
                                
                                <p style="margin:0 0 8px 0;"><strong>Background Check:</strong></p>
                                <p style="margin:0 0 18px 0;">
                                    There will be a detailed background check by a third party as part of the company policy and client requirement.
                                </p>
                                
                                {{bond_section|safe}}
                                
                                <p style="margin:0 0 8px 0;"><strong>Work Mode:</strong> {{work_mode}}</p>
                                <p style="margin:0 0 8px 0;">
                                    <strong>Date of Joining:</strong> {{joining_date}} (Reporting time 10:30 AM)
                                </p>
                                <p style="margin:0 0 22px 0;">
                                    <strong>Address:</strong> {{office_address}}
                                </p>
                                
                                <p style="margin:0 0 18px 0;">
                                    We look forward to welcoming you to the Knowcraft team.<br>
                                    Let us know if you have any queries.
                                </p>
                                
                                <br>
                                <p style="margin:20px 0 6px 0;color:#555555;">Warm Regards,</p>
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

    # ---------------- Context ----------------
    context = {
        "candidate_name": candidate.candidate_name,
        "designation": candidate.job.mrf.designation.name,
        "department": candidate.job.mrf.department.name,
        "acceptance_deadline": "48 hours",
        "joining_date": candidate.joining_date.strftime('%d-%m-%Y') if candidate.joining_date else '',
        "office_address": feedback.get('preferred_location') or candidate.job.mrf.location,
        "work_mode": feedback.get("work_mode") or "Work From Office",
        "bond_section": bond_section,
    }

    template = Template(html_template)
    html_rendered = template.render(Context(context))

    primary_to, offer_cc = normalize_single_recipient_and_cc(
        candidate.candidate_email,
        always_cc_hr=True,
    )
    send_email(
        to=primary_to or candidate.candidate_email,
        subject=f"Offer Letter - {candidate.candidate_name}",
        cc=offer_cc,
        use_default_cc=True,
        template=html_rendered,
        text='',
        event="offer_letter_zoho_sent",
        email_type="candidate",
        candidate=candidate
    )
    send_text(to=candidate.candidate_phone, candidate=candidate, event='offer_letter_zoho_sent', text=f"""
Hi {candidate.candidate_name},  

We are pleased to offer you the position of {candidate.job.mrf.designation.name} in the {candidate.job.mrf.department.name} team at Knowcraft Analytics Private Limited.

Please find your Offer Letter (PDF) attached. It includes details about your compensation, benefits, and terms of employment.

Kindly share the signed Offer Letter along with the last page mentioning the compensation package by 48 Hours. After this date, the offer will be automatically revoked.

General Policies:
- 24 earned leaves per year
- 10–11 national holidays
- Background verification will be conducted by a third party as per company policy

{bond_section}

Work Mode: {feedback.get("work_mode") or "Work From Office"}
Date of Joining: {candidate.joining_date.strftime('%d-%m-%Y') if candidate.joining_date else ''} (Reporting time: 10:30 AM)
Office Address: {feedback.get('preferred_location') or candidate.job.mrf.location}

We look forward to welcoming you to the Knowcraft team.
Please let us know if you have any questions.

Warm Regards,
Team – HR
Knowcraft Analytics Private Limited""")

def recall_zoho_offer(offer_document):
    """
    Recalls an offer document from Zoho Sign using its request_id.
    """
    try:
        raw_response = offer_document.raw_response
        if not raw_response or "requests" not in raw_response:
            print("Cannot recall Zoho offer: No raw_response with request_id found.")
            return False

        request_id = raw_response["requests"].get("request_id")
        if not request_id:
            print("Cannot recall Zoho offer: request_id missing.")
            return False

        access_token = get_access_token()
        url = f"https://sign.zoho.in/api/v1/requests/{request_id}/recall"
        
        headers = {
            "Authorization": f"Zoho-oauthtoken {access_token}"
        }

        resp = requests.post(url, headers=headers)
        
        # If successfully recalled, it typically returns 200 OK
        if resp.status_code == 200:
            print(f"Successfully recalled Zoho document {request_id}")
            return True
        else:
            print(f"Failed to recall Zoho document {request_id}: {resp.text}")
            return False
            
    except Exception as e:
        print(f"Exception during Zoho recall: {e}")
        return False

def mark_manual_esign_upload_meta(existing_meta=None, override_meta=None):
    """Return source_meta marking an e-sign document as manually uploaded by HR."""
    base = dict(existing_meta or {})
    if isinstance(override_meta, dict):
        base.update(override_meta)
    base["auto_generated"] = False
    base["direct_zoho"] = False
    base["manual_upload"] = True
    return base


def is_manual_esign_upload(document_task):
    """Return True when the DocumentEsignTask holds a manually uploaded source_file."""
    if not document_task or not getattr(document_task, "source_file", None):
        return False
    meta = getattr(document_task, "source_meta", None) or {}
    if meta.get("manual_upload"):
        return True
    return not bool(meta.get("auto_generated"))


def send_document_to_zoho_sign(document_task):
    """
    Sends one DocumentEsignTask's source_file to Zoho Sign for the candidate to sign.
    Single signer (candidate only) — no HR view/approval chain, since these are
    statutory onboarding forms, not the offer letter.
    """
    if not document_task.source_file:
        print(
            f"No source_file on {document_task.doc_type} for "
            f"{document_task.job_application.candidate_name} — cannot send to Zoho Sign."
        )
        return None
 
    app = document_task.job_application
    access_token = get_access_token()
    headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
 
    actions = [
        {
            "recipient_name": app.candidate_name,
            "recipient_email": app.work_email,
            "action_type": "SIGN",
            "signing_order": 1,
        }
    ]
 
    payload = {
        "data": json.dumps({
            "requests": {
                "request_name": f"{document_task.get_doc_type_display()} - {app.candidate_name}",
                "is_sequential": True,
                "actions": actions,
            }
        })
    }
 
    filename = document_task.source_file.name.split("/")[-1]
    files = {"file": (filename, document_task.source_file.open("rb"), "application/pdf")}
 
    try:
        response = requests.post(f"{ZOHO_SIGN_URL}/requests", headers=headers, data=payload, files=files)
        data = response.json()
 
        request_id = data["requests"]["request_id"]
        document_ids = data["requests"].get("document_ids", [])
        document_id = document_ids[0].get("document_id") if document_ids else None
 
        document_task.zoho_request_id = request_id
        document_task.zoho_document_id = document_id
        document_task.status = "sent"
        document_task.sent_at = timezone.now()
        document_task.raw_response = data
        document_task.save(update_fields=[
            "zoho_request_id", "zoho_document_id", "status", "sent_at", "raw_response"
        ])
        return data
 
    except requests.exceptions.RequestException as e:
        print(f"Zoho Sign request failed for {document_task.doc_type} / {app.candidate_name}: {e}")
    except KeyError:
        print(f"Unexpected Zoho Sign response for {document_task.doc_type}: {response.text}")
    except Exception as e:
        print(f"Unable to send {document_task.doc_type} to Zoho Sign: {e}")
 
    return None


def _resolve_statutory_recipient_email(candidate):
    """Return preferred e-sign email for a statutory document (work_email first, then personal email)."""
    return (
        getattr(candidate, "work_email", None)
        or getattr(candidate, "candidate_email", None)
        or getattr(candidate, "email", None)
        or ""
    ).strip()


def _statutory_default_rects(doc_type):
    """Fallback Zoho Sign signature/date coordinates if pdfplumber inspection yields no cues."""
    sig_w, sig_h = 105, 20
    date_w, date_h = 90, 14
    if doc_type == "NDA":
        return {
            "page_no": 3,
            "hr_sig": {"x_coord": 72, "y_coord": 299, "abs_width": sig_w, "abs_height": sig_h},
            "cand_sig": {"x_coord": 316, "y_coord": 299, "abs_width": sig_w, "abs_height": sig_h},
            "sign_date": {"x_coord": 344, "y_coord": 349, "abs_width": date_w, "abs_height": date_h},
        }
    if doc_type == "BOND":
        return {
            "page_no": 1,
            "cand_sig": {"x_coord": 61, "y_coord": 92, "abs_width": sig_w, "abs_height": sig_h},
            "hr_sig": {"x_coord": 61, "y_coord": 164, "abs_width": sig_w, "abs_height": sig_h},
            "official_sig": {"x_coord": 428, "y_coord": 274, "abs_width": sig_w, "abs_height": sig_h},
            "sign_date": {"x_coord": 90, "y_coord": 141, "abs_width": date_w, "abs_height": date_h},
        }
    if doc_type in STATUTORY_SINGLE_SIGNER_TYPES:
        return {
            "page_no": 0,
            "cand_sig": {"x_coord": 50, "y_coord": 439, "abs_width": sig_w, "abs_height": sig_h},
            "sign_date": {"x_coord": 80, "y_coord": 489, "abs_width": date_w, "abs_height": date_h},
        }
    return {
        "page_no": 9,
        "hr_sig": {"x_coord": 61, "y_coord": 142, "abs_width": sig_w, "abs_height": sig_h},
        "cand_sig": {"x_coord": 61, "y_coord": 269, "abs_width": sig_w, "abs_height": sig_h},
        "sign_date": {"x_coord": 89, "y_coord": 321, "abs_width": date_w, "abs_height": date_h},
    }


def _clamp_statutory_sig_y(underline_word, page_words):
    """Compute y_coord just above an underline while clearing any text directly above it."""
    ux0 = underline_word["x0"]
    ux1 = underline_word["x1"]
    utop = underline_word["top"]
    above = [
        w for w in page_words
        if (utop - 55) <= w["top"] < (utop - 2)
        and w["x1"] >= (ux0 - 40)
        and w["x0"] <= (ux1 + 90)
    ]
    anchor_bottom = max((w["bottom"] for w in above), default=0)
    sig_y = int(round(utop - 17))
    if anchor_bottom:
        sig_y = max(int(round(anchor_bottom + 4)), sig_y)
    return max(40, sig_y)


def _extract_statutory_signature_field_rects(pdf_bytes, doc_type, candidate_name=None):
    """
    Locate signature and sign-date coordinates for any Statutory Document PDF (SA,
    NDA, BOND, ISMS_1, ISMS_2) using pdfplumber text and underline cues.
    Additionally places a Candidate Signature widget on the **right side near the
    bottom** of *every page* (required for legal eSign docs). The final-page
    HR/candidate fields (and date) are left untouched. HANDBOOK is excluded.
    """
    code = (doc_type or "").strip().upper()
    sig_w, sig_h = 105, 20
    date_w_px, date_h_px = 90, 14
    rects = _statutory_default_rects(code)
    rects["cand_sigs_per_page"] = []  # (page_idx, rect) tuples for right-side sigs on EVERY page
    cand_tokens = [
        tok.lower()
        for tok in str(candidate_name or "").replace("(", " ").replace(")", " ").split()
        if len(tok) >= 3
    ]

    try:
        import io
        import pdfplumber

        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            pages = list(pdf.pages)
            if not pages:
                return rects

            target_idx = None
            target_words = []
            target_underlines = []

            if code in STATUTORY_SINGLE_SIGNER_TYPES:
                rects["page_no"] = len(pages) - 1
                for idx in range(len(pages) - 1, -1, -1):
                    page_text = pages[idx].extract_text() or ""
                    words = pages[idx].extract_words() or []
                    underlines = [
                        w for w in words
                        if len(w.get("text", "")) >= 8 and set(w.get("text", "")) == {"_"}
                    ]
                    if underlines and (
                        "EMPLOYEE ACKNOWLEDGMENT" in page_text.upper()
                        or "E-SIGNATURE" in page_text.upper()
                        or idx == len(pages) - 1
                    ):
                        target_idx = idx
                        target_words = words
                        target_underlines = underlines
                        break
            else:
                for idx, page in enumerate(pages):
                    page_text = page.extract_text() or ""
                    words = page.extract_words() or []
                    underlines = [
                        w for w in words
                        if len(w.get("text", "")) >= 8 and set(w.get("text", "")) == {"_"}
                    ]
                    if len(underlines) < 2:
                        continue
                    upper_text = page_text.upper()
                    if (
                        "AUTHORIZED SIGNATORY" in upper_text
                        or "NIKITA" in upper_text
                        or "PRATIK" in upper_text
                        or "SIGNED AND DELIVERED BY" in upper_text
                        or "ACCEPTED AND AGREED" in upper_text
                    ):
                        target_idx = idx
                        target_words = words
                        target_underlines = underlines
                        break

            if target_idx is None or not target_underlines:
                # Still add per-page sigs even if final-page detection failed
                pass
            else:
                rects["page_no"] = target_idx
                cand_line = None
                hr_line = None
                official_line = None

                for u in target_underlines:
                    below = [
                        w for w in target_words
                        if (u["bottom"] - 1) <= w["top"] <= (u["bottom"] + 55)
                        and w["x1"] >= (u["x0"] - 40)
                        and w["x0"] <= (u["x1"] + 90)
                    ]
                    below_text = " ".join(w.get("text", "").lower() for w in below)
                    if any(k in below_text for k in ("pratik", "official", "director")):
                        official_line = official_line or u
                    elif any(k in below_text for k in ("signatory", "nikita", "knowcraft", "hr manager")):
                        hr_line = hr_line or u
                    elif (cand_tokens and any(tok in below_text for tok in cand_tokens)) or any(
                        k in below_text for k in ("employee", "date:")
                    ):
                        cand_line = cand_line or u

                if code in STATUTORY_SINGLE_SIGNER_TYPES:
                    cand_line = cand_line or target_underlines[-1]
                elif code == "NDA":
                    by_x = sorted(target_underlines, key=lambda w: w["x0"])
                    hr_line = hr_line or by_x[0]
                    cand_line = cand_line or by_x[-1]
                elif code == "BOND":
                    by_top = sorted(target_underlines, key=lambda w: w["top"])
                    cand_line = cand_line or by_top[0]
                    if len(by_top) >= 2:
                        hr_line = hr_line or by_top[1]
                    if len(by_top) >= 3:
                        official_line = official_line or by_top[2]
                else:  # SA
                    by_top = sorted(target_underlines, key=lambda w: w["top"])
                    hr_line = hr_line or by_top[0]
                    if len(by_top) >= 2:
                        cand_line = cand_line or by_top[1]

                if hr_line is not None:
                    rects["hr_sig"] = {
                        "x_coord": max(40, int(round(hr_line["x0"]))),
                        "y_coord": _clamp_statutory_sig_y(hr_line, target_words),
                        "abs_width": sig_w,
                        "abs_height": sig_h,
                    }
                if cand_line is not None:
                    rects["cand_sig"] = {
                        "x_coord": max(40, int(round(cand_line["x0"]))),
                        "y_coord": _clamp_statutory_sig_y(cand_line, target_words),
                        "abs_width": sig_w,
                        "abs_height": sig_h,
                    }
                if official_line is not None:
                    rects["official_sig"] = {
                        "x_coord": max(40, int(round(official_line["x0"]))),
                        "y_coord": _clamp_statutory_sig_y(official_line, target_words),
                        "abs_width": sig_w,
                        "abs_height": sig_h,
                    }

                # Match exact "Date:" cue (colon distinguishes signature Date: from table labels)
                date_words = [
                    w for w in target_words
                    if w.get("text", "").strip().lower().startswith("date:")
                ]
                if cand_line is not None and date_words:
                    same_col_dates = [
                        w for w in date_words
                        if w["top"] >= (cand_line["top"] - 2)
                        and w["x1"] >= (cand_line["x0"] - 40)
                        and w["x0"] <= (cand_line["x1"] + 90)
                    ]
                    chosen_date = (
                        min(same_col_dates, key=lambda w: w["top"] - cand_line["top"])
                        if same_col_dates
                        else min(date_words, key=lambda w: abs(w["top"] - cand_line["bottom"]))
                    )
                elif date_words:
                    chosen_date = date_words[-1]
                else:
                    chosen_date = None

                if chosen_date is not None:
                    rects["sign_date"] = {
                        "x_coord": int(round(chosen_date["x1"] + 5)),
                        "y_coord": max(40, int(round(chosen_date["top"] - 1))),
                        "abs_width": date_w_px,
                        "abs_height": date_h_px,
                    }

            # 2. Per-page candidate signature on RIGHT SIDE near bottom of EVERY page
            #    (for all statutory eSign docs). Does not affect final-page fields.
            sig_w_right, sig_h_right = 145, 32
            for p_idx, page in enumerate(pages):
                page_w = getattr(page, "width", 612) or 612
                page_h = getattr(page, "height", 792) or 792
                right_x = max(320, int(page_w - 155))   # right corner
                bottom_y = int(page_h - 110)            # default near bottom
                words = page.extract_words() or []
                if words:
                    lowest_on_right = max(
                        (w.get("bottom", 0) for w in words if w.get("x1", 0) > right_x - 10),
                        default=0,
                    )
                    if lowest_on_right:
                        bottom_y = max(bottom_y, int(lowest_on_right + 14))

                rect = {
                    "x_coord": right_x,
                    "y_coord": max(60, min(bottom_y, int(page_h - 48))),
                    "abs_width": sig_w_right,
                    "abs_height": sig_h_right,
                }
                rects["cand_sigs_per_page"].append((p_idx, rect))
    except Exception:
        pass
    return rects


def _resolve_statutory_signatories(candidate, doc_type, recipient_email, role_overrides=None):
    """
    Build Zoho Sign sequential action definitions and role mapping for a statutory
    document type:
      - SA, NDA, BOND: HR Signatory (order 1) -> Candidate (order 2) [+ optional Official for BOND]
      - ISMS_1, ISMS_2: Candidate only (order 1)
    """
    overrides = role_overrides or {}
    code = (doc_type or "").strip().upper()
    candidate_name = (getattr(candidate, "candidate_name", None) or "").strip() or "Candidate"

    def _pick_override(*keys):
        for k in keys:
            if isinstance(overrides.get(k), dict):
                return overrides[k]
            for ok, ov in overrides.items():
                if str(ok).lower() == str(k).lower() and isinstance(ov, dict):
                    return ov
        return {}

    cand_ov = _pick_override("Candidate", "Employee", "R2", "R1")
    cand_name = (cand_ov.get("recipient_name") or candidate_name).strip()
    cand_email = (cand_ov.get("recipient_email") or recipient_email).strip()

    if code in STATUTORY_SINGLE_SIGNER_TYPES:
        actions = [
            {
                "recipient_name": cand_name,
                "recipient_email": cand_email,
                "action_type": "SIGN",
                "signing_order": 1,
                "verify_recipient": False,
            }
        ]
        return actions, {1: "candidate"}, 15, 2

    hr_ov = _pick_override("HR", "R1")
    hr_name = (
        hr_ov.get("recipient_name")
        or getattr(settings, "ZOHO_HR_SIGNATORY_NAME", None)
        or _DEFAULT_HR_SIGNATORY_NAME
    ).strip()
    hr_email = (
        hr_ov.get("recipient_email")
        or getattr(settings, "ZOHO_HR_SIGNATORY_EMAIL", None)
        or _DEFAULT_HR_SIGNATORY_EMAIL
    ).strip()

    actions = [
        {
            "recipient_name": hr_name,
            "recipient_email": hr_email,
            "action_type": "SIGN",
            "signing_order": 1,
            "verify_recipient": False,
        },
        {
            "recipient_name": cand_name,
            "recipient_email": cand_email,
            "action_type": "SIGN",
            "signing_order": 2,
            "verify_recipient": False,
        },
    ]
    role_map = {1: "hr", 2: "candidate"}

    if code == "BOND":
        official_ov = _pick_override("Official", "Management", "R3")
        official_email = (
            official_ov.get("recipient_email")
            or getattr(settings, "ZOHO_BOND_OFFICIAL_SIGNATORY_EMAIL", None)
            or ""
        ).strip()
        if official_email:
            official_name = (
                official_ov.get("recipient_name")
                or getattr(settings, "ZOHO_BOND_OFFICIAL_SIGNATORY_NAME", None)
                or "Pratik Shah"
            ).strip()
            actions.append(
                {
                    "recipient_name": official_name,
                    "recipient_email": official_email,
                    "action_type": "SIGN",
                    "signing_order": 3,
                    "verify_recipient": False,
                }
            )
            role_map[3] = "official"

    return actions, role_map, 15, 2


def _build_statutory_zoho_action_fields(action_id, doc_id, rects, role_kind):
    """Build Zoho Sign widgets for an HR, Candidate, or Official statutory action.

    For Candidate we ALSO add a signature widget on the *right side near the
    bottom* of every page (in addition to the final acceptance-page field
    and date — those are left completely untouched). This fulfills the per-page
    eSign requirement for SA, NDA, BOND, ISMS_1, ISMS_2.
    """
    page_no = rects.get("page_no", 0)
    if role_kind == "hr":
        if "hr_sig" not in rects:
            return []
        return [
            _build_zoho_signature_field(action_id, doc_id, page_no, rects["hr_sig"], "HR Signature")
        ]
    if role_kind == "official":
        if "official_sig" not in rects:
            return []
        return [
            _build_zoho_signature_field(
                action_id, doc_id, page_no, rects["official_sig"], "Official Signature"
            )
        ]

    # Candidate: final-page signature + date + per-page signatures on every page
    fields = [
        _build_zoho_signature_field(
            action_id, doc_id, page_no, rects.get("cand_sig", {"x_coord": 50, "y_coord": 400, "abs_width": 105, "abs_height": 20}),
            "Employee Signature"
        ),
        _build_zoho_date_field(action_id, doc_id, page_no, rects.get("sign_date", {"x_coord": 80, "y_coord": 450, "abs_width": 90, "abs_height": 14}), "Sign Date"),
    ]

    for p_idx, r in rects.get("cand_sigs_per_page", []):
        label = f"Candidate Signature (Page {p_idx + 1})"
        fields.append(
            _build_zoho_signature_field(action_id, doc_id, p_idx, r, label)
        )

    return fields


def send_statutory_document_to_zoho(
    candidate,
    doc_type,
    document_task=None,
    reconfirmed_joining_date=None,
    branch_address=None,
    extra_data=None,
    is_quicksend=True,
    zoho_only=False,
    role_overrides=None,
    recipient_email=None,
    request_name=None,
    notes=None,
    use_kyc_ocr=True,
    force_regenerate=False,
):
    """
    Generate one Statutory Document PDF directly from code / Statutory Documents/
    and upload it to Zoho Sign via POST /requests -> PUT fields -> POST /submit.
    Persists generated PDF to DocumentEsignTask.source_file and Zoho IDs/status.

    NEW: Pre-flight check on OnboardingForm fields (Gender, Permanent Address as per Aadhar,
    PAN, Father Name, Age, Notice Periods) for statutory types only (HANDBOOK excluded).
    If missing, returns "ready_fallback", creates HR task, sets status=pending and
    blocks Zoho dispatch / PDF generation.
    """
    import logging
    from django.core.files.base import ContentFile
    from onboarding.models import DocumentEsignTask
    from .pdf_maker import generate_statutory_document_pdf
    from .task_generation import create_task

    logger = logging.getLogger(__name__)
    code = (doc_type or "").strip().upper()
    if code not in STATUTORY_DIRECT_DOC_TYPES:
        raise ValueError(f"Unsupported statutory document type for direct Zoho e-sign: {doc_type}")

    candidate_name = (getattr(candidate, "candidate_name", None) or "").strip() or "Candidate"
    target_email = (recipient_email or _resolve_statutory_recipient_email(candidate)).strip()
    has_zoho_creds = _has_zoho_oauth_config()

    # Never overwrite an HR-uploaded manual source_file unless force_regenerate=True.
    if document_task is not None and not force_regenerate and is_manual_esign_upload(document_task):
        logger.info(
            "Preserving manual source_file on %s for %s; skipping statutory auto-generation.",
            code,
            candidate_name,
        )
        return {
            "status": "skipped_manual_upload",
            "mode": "manual_upload_preserved",
            "doc_type": code,
            "doc_type_display": document_task.get_doc_type_display(),
            "task_id": str(document_task.id),
            "task_status": document_task.status,
            "zoho_request_id": document_task.zoho_request_id,
            "zoho_document_id": document_task.zoho_document_id,
        }

    # Pre-flight guard — must exist before PDF gen + Zoho dispatch (blocks both
    # generate_esign_documents(auto_send_statutory=True) and send_documents_for_esign).
    from django.core.exceptions import ObjectDoesNotExist
    try:
        form = getattr(candidate, "onboarding_form", None)
    except ObjectDoesNotExist:
        form = None
    if not form or not form.has_required_esign_preflight_fields():
        logger.info(
            "Blocking auto-dispatch of %s for %s: missing pre-flight fields "
            "(Gender, Permanent Address as per Aadhar, PAN, Father Name, Age, "
            "Notice Period Probation/Confirmation).",
            code,
            candidate_name,
        )
        if document_task is None:
            document_task, _ = DocumentEsignTask.objects.get_or_create(
                job_application=candidate,
                doc_type=code,
                defaults={"generated_at": timezone.now()},
            )
        if not getattr(document_task, "source_file", None):
            create_task(
                candidate,
                "Complete pre-flight fields for statutory e-sign",
                description=(
                    "Update the Onboarding Form with: Gender, Permanent Address (as per Aadhar), "
                    "PAN, Father Name, Age, Notice Period (On Probation), Notice Period "
                    "(Post-Confirmation). These are required before auto-generating/sending "
                    "statutory documents to Zoho Sign."
                ),
                due_date=timezone.now().date() + timezone.timedelta(days=1),
            )
            document_task.status = "pending"
            document_task.save(update_fields=["status"])
        return {
            "status": "ready_fallback",
            "mode": "preflight_missing",
            "doc_type": code,
            "task_id": str(document_task.id),
        }

    if zoho_only and not has_zoho_creds:
        raise ZohoSignDispatchError("Zoho Sign credentials are not configured.")
    if zoho_only and not target_email:
        raise ZohoSignDispatchError(
            f"Candidate email is required to send {code} through Zoho Sign."
        )

    filename, pdf_bytes, _ = generate_statutory_document_pdf(
        candidate,
        doc_type=code,
        reconfirmed_joining_date=reconfirmed_joining_date,
        branch_address=branch_address,
        extra_data=extra_data,
        for_esign=True,
        use_kyc_ocr=use_kyc_ocr,
    )

    if document_task is None:
        document_task, _ = DocumentEsignTask.objects.get_or_create(
            job_application=candidate,
            doc_type=code,
            defaults={"generated_at": timezone.now()},
        )

    existing_meta = dict(getattr(document_task, "source_meta", None) or {})
    existing_meta.update(
        {
            "auto_generated": True,
            "direct_zoho": True,
            "generated_filename": filename,
        }
    )
    document_task.source_meta = existing_meta
    if not document_task.generated_at:
        document_task.generated_at = timezone.now()
    document_task.source_file.save(filename, ContentFile(pdf_bytes), save=False)

    if not has_zoho_creds or not target_email:
        document_task.status = "ready"
        document_task.save()
        return {
            "status": "ready_fallback",
            "mode": "local_pdf_generated",
            "doc_type": code,
            "filename": filename,
            "task_id": str(document_task.id),
            "zoho_request_id": document_task.zoho_request_id,
            "zoho_document_id": document_task.zoho_document_id,
        }

    rects = _extract_statutory_signature_field_rects(
        pdf_bytes, code, candidate_name=candidate_name
    )
    actions, role_map, expiration_days, reminder_period = _resolve_statutory_signatories(
        candidate, code, recipient_email=target_email, role_overrides=role_overrides
    )

    label = _STATUTORY_REQUEST_LABELS.get(code) or document_task.get_doc_type_display()
    resolved_request_name = request_name or f"{label} - {candidate_name}"
    resolved_notes = notes or (
        f"Dear {candidate_name},\n\n"
        f"Please review and sign your Knowcraft Analytics {label}.\n\n"
        f"Regards,\nTeam HR"
    )

    access_token = get_access_token()
    headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}

    resp_data = _upload_pdf_attach_fields_and_submit(
        headers=headers,
        filename=filename,
        pdf_bytes=pdf_bytes,
        request_name=resolved_request_name,
        actions=actions,
        build_fields_fn=lambda act, doc_id: _build_statutory_zoho_action_fields(
            act["action_id"],
            doc_id,
            rects,
            role_map.get(act.get("signing_order"), "candidate"),
        ),
        expiration_days=expiration_days,
        reminder_period=reminder_period,
        notes=resolved_notes,
        is_quicksend=is_quicksend,
    )

    req_payload = resp_data.get("requests") or {}
    request_id = req_payload.get("request_id")
    doc_ids = req_payload.get("document_ids") or []
    doc_id = doc_ids[0].get("document_id") if doc_ids else None
    if zoho_only and (not request_id or not doc_id):
        raise ZohoSignDispatchError(
            f"Zoho Sign did not return request/document IDs for {code}."
        )

    document_task.zoho_request_id = request_id
    document_task.zoho_document_id = doc_id
    document_task.status = "sent" if is_quicksend else "ready"
    if is_quicksend:
        document_task.sent_at = timezone.now()
    document_task.raw_response = resp_data
    document_task.source_meta["recipient_email"] = target_email
    document_task.save()

    logger.info(
        "Direct Zoho e-sign dispatched %s for %s (request_id=%s)",
        code,
        candidate_name,
        request_id,
    )

    return {
        "status": "success",
        "mode": "zoho_sign_pdf_direct",
        "doc_type": code,
        "doc_type_display": document_task.get_doc_type_display(),
        "filename": filename,
        "task_id": str(document_task.id),
        "zoho_request_id": request_id,
        "zoho_document_id": doc_id,
        "task_status": document_task.status,
        "response": resp_data,
    }


def send_statutory_documents_to_zoho(
    candidate,
    doc_types=None,
    include_bond=None,
    is_quicksend=True,
    zoho_only=False,
    role_overrides=None,
    branch_address=None,
    extra_data=None,
    reconfirmed_joining_date=None,
    use_kyc_ocr=True,
    force_resend=False,
    force_regenerate=False,
):
    """
    Dispatch multiple Statutory Documents directly to Zoho Sign for a candidate.
    Skips documents already in sent/viewed/signed/completed unless force_resend=True.
    """
    from onboarding.models import DocumentEsignTask
    from .esign_tasks import is_bond_applicable

    ordered_defaults = ["SA", "NDA", "ISMS_1", "ISMS_2"]
    if include_bond is None:
        include_bond = is_bond_applicable(candidate)
    if include_bond:
        ordered_defaults.append("BOND")

    if doc_types:
        targets = []
        for raw_dt in doc_types:
            dt = str(raw_dt).strip().upper()
            if dt and dt in STATUTORY_DIRECT_DOC_TYPES and dt not in targets:
                targets.append(dt)
    else:
        targets = ordered_defaults

    results = []
    for code in targets:
        task, _ = DocumentEsignTask.objects.get_or_create(
            job_application=candidate,
            doc_type=code,
            defaults={"generated_at": timezone.now()},
        )
        if not force_resend and task.status in ("sent", "reminded", "viewed", "signed", "completed"):
            results.append(
                {
                    "doc_type": code,
                    "doc_type_display": task.get_doc_type_display(),
                    "status": "skipped_existing",
                    "task_status": task.status,
                    "task_id": str(task.id),
                    "zoho_request_id": task.zoho_request_id,
                    "zoho_document_id": task.zoho_document_id,
                }
            )
            continue

        if not force_resend and not force_regenerate and is_manual_esign_upload(task):
            results.append(
                {
                    "doc_type": code,
                    "doc_type_display": task.get_doc_type_display(),
                    "status": "skipped_manual_upload",
                    "mode": "manual_upload_preserved",
                    "task_status": task.status,
                    "task_id": str(task.id),
                    "zoho_request_id": task.zoho_request_id,
                    "zoho_document_id": task.zoho_document_id,
                }
            )
            continue

        try:
            res = send_statutory_document_to_zoho(
                candidate=candidate,
                doc_type=code,
                document_task=task,
                reconfirmed_joining_date=reconfirmed_joining_date,
                branch_address=branch_address,
                extra_data=extra_data,
                is_quicksend=is_quicksend,
                zoho_only=zoho_only,
                role_overrides=role_overrides,
                use_kyc_ocr=use_kyc_ocr,
                force_regenerate=force_regenerate,
            )
            results.append(res)
        except Exception as exc:
            results.append(
                {
                    "doc_type": code,
                    "doc_type_display": task.get_doc_type_display(),
                    "status": "error",
                    "error": str(exc),
                    "task_id": str(task.id),
                }
            )

    return results


def send_undertaking_signoff(app):
    """
    Sends the 'Undertaking Sign-off Document' Zoho Sign template to the candidate.
    Template fields: Date, Crafter, Crafter Code
    The template must be pre-created in Zoho Sign with the name
    'Undertaking Sign-off Document'.

    Uses the template-based approach (createdocument API).
    """
    import logging
    logger = logging.getLogger(__name__)

    # Template ID from Zoho Sign — set this in settings or hardcode after creation.
    template_id = getattr(settings, 'ZOHO_UNDERTAKING_TEMPLATE_ID', None)
    if not template_id:
        logger.error(
            f"ZOHO_UNDERTAKING_TEMPLATE_ID not configured in settings. "
            f"Cannot send undertaking sign-off for {app.candidate_name}."
        )
        return None

    # Resolve Crafter name and code from the OnboardingForm
    crafter_name = app.candidate_name
    crafter_code = ""
    try:
        onboarding_form = app.onboarding_form
        crafter_name = f"{onboarding_form.first_name or ''} {onboarding_form.last_name or ''}".strip() or app.candidate_name
        crafter_code = onboarding_form.crafter_id or ""
    except Exception:
        logger.warning(f"No onboarding form found for {app.candidate_name}. Using defaults.")

    crafter_code = (crafter_code or "").strip() or "N/A"

    recipient_email = getattr(app, 'work_email', None)
    if not recipient_email:
        logger.warning(f"No work_email for {app.candidate_name}. Skipping undertaking sign-off.")
        return None

    access_token = get_access_token()
    headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}

    # ── Fetch template to get the action_id (required by createdocument API) ──
    try:
        tpl_resp = requests.get(f"https://sign.zoho.in/api/v1/templates/{template_id}", headers=headers)
        tpl_resp.raise_for_status()
        tpl_data = tpl_resp.json().get("templates", {})
        tpl_actions = tpl_data.get("actions", [])
        action_id = tpl_actions[0].get("action_id") if tpl_actions else None
        if not action_id:
            logger.error(f"No action_id found in template {template_id} for {app.candidate_name}.")
            return None
        logger.info(f"Fetched action_id={action_id} from template {template_id}")
    except Exception as e:
        logger.error(f"Failed to fetch Zoho Sign template {template_id}: {e}")
        return None

    url = f"https://sign.zoho.in/api/v1/templates/{template_id}/createdocument"
    today_str = timezone.now().strftime("%b %d %Y")

    note_message = (
        f"Hello Crafter,<br>"
        f"Welcome to Knowcraft Analytics!<br><br>"
        f"As part of your onboarding process, we request you to review and complete the "
        f"sign-off of the onboarding documents shared with you. These documents contain "
        f"important information related to your employment, company policies, and onboarding formalities.<br><br>"
        f"Kindly ensure that all required documents are reviewed and signed at the earliest "
        f"to facilitate the seamless completion of your onboarding process.<br><br>"
        f"Should you have any questions or require assistance while completing the documentation, "
        f"please feel free to reach out.<br><br>"
        f"We look forward to having you on board and wish you a successful journey with Knowcraft Analytics.<br><br>"
        f"Regards,<br>"
        f"Team HR"
    )

    payload = {
        "data": json.dumps({
            "templates": {
                "request_name": f"Undertaking Sign-off - {app.candidate_name}",
                "actions": [
                    {
                        "action_id": action_id,
                        "role": "candidate",
                        "recipient_name": app.candidate_name,
                        "recipient_email": recipient_email,
                        "action_type": "SIGN",
                        "signing_order": 1,
                    }
                ],
                "field_data": {
                    "field_text_data": {
                        "Crafter": crafter_name,
                        "Crafter Code": crafter_code,
                    },
                    "field_date_data": {
                        "Date": today_str,
                    }
                },
                "notes": note_message,
            }
        }),
        "is_quicksend": True,
    }

    try:
        logger.info(f"Sending undertaking sign-off for {app.candidate_name} to {recipient_email}. Template: {template_id}")
        resp = requests.post(url, headers=headers, data=payload)
        if resp.status_code >= 400:
            logger.error(
                f"Zoho Sign createdocument failed for {app.candidate_name}: "
                f"status={resp.status_code}, body={resp.text[:1000]}"
            )
            return None
        data = resp.json()

        request_id = data["requests"]["request_id"]
        document_ids = data["requests"].get("document_ids", [])
        document_id = document_ids[0].get("document_id") if document_ids else None

        # Store as a DocumentEsignTask so the webhook can track signing status
        from onboarding.models import DocumentEsignTask
        document_task, created = DocumentEsignTask.objects.get_or_create(
            job_application=app,
            doc_type="UNDERTAKING",
        )
        if not created:
            document_task.reset_signature_state()
        document_task.zoho_request_id = request_id
        document_task.zoho_document_id = document_id
        document_task.status = "sent"
        document_task.sent_at = timezone.now()
        document_task.raw_response = data
        document_task.save()

        try:
            from django.core.files.base import ContentFile
            from django.utils.text import slugify

            candidate_name = slugify(app.candidate_name) or "candidate"
            document_task.source_file.save(
                f"{candidate_name}-undertaking-sent.pdf",
                ContentFile(download_zoho_sign_pdf(request_id)),
            )
        except Exception:
            logger.exception(
                "Failed to save the sent undertaking document for request %s.",
                request_id,
            )

        logger.info(f"Undertaking sign-off sent to {app.candidate_name} ({recipient_email})")
        return data

    except requests.exceptions.RequestException as e:
        logger.error(f"Zoho Sign request failed for undertaking sign-off / {app.candidate_name}: {e}")
    except KeyError:
        logger.error(f"Unexpected Zoho Sign response for undertaking sign-off: {resp.text[:1000]}")
    except Exception as e:
        logger.error(f"Unable to send undertaking sign-off to Zoho Sign: {e}")

    return None

def test_undertaking_signoff(email="zeelsh820@gmail.com", name="Zeelsh Sonagara"):
    """
    Standalone test for the Zoho Sign undertaking sign-off template.
    Run from Django shell:
        from onboarding.utils.zoho_sign import test_undertaking_signoff
        test_undertaking_signoff()
    Or with custom values:
        test_undertaking_signoff(email="test@example.com", name="Test User")
    """
    import logging
    logger = logging.getLogger(__name__)

    template_id = getattr(settings, 'ZOHO_UNDERTAKING_TEMPLATE_ID', None)
    if not template_id:
        print("ERROR: ZOHO_UNDERTAKING_TEMPLATE_ID not set in settings.")
        return

    print(f"Template ID: {template_id}")
    print(f"Recipient: {name} <{email}>")

    access_token = get_access_token()
    if not access_token:
        print("ERROR: Could not get Zoho access token.")
        return

    print(f"Access token: {access_token[:20]}...")

    # ── Step 1: Fetch template details to see roles & fields ──────────
    detail_url = f"https://sign.zoho.in/api/v1/templates/{template_id}"
    headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}

    print("\n── Fetching template details ──")
    action_id = None
    try:
        detail_resp = requests.get(detail_url, headers=headers)
        print(f"Status: {detail_resp.status_code}")
        if detail_resp.status_code < 300:
            raw_json = detail_resp.json()
            tpl = raw_json.get("templates", {})

            # Print full raw actions for debugging
            actions = tpl.get("actions", [])
            print(f"\nTemplate name: {tpl.get('template_name')}")
            print(f"\nFull actions JSON:")
            print(json.dumps(actions, indent=2))

            # Try to extract action_id
            if actions:
                action_id = actions[0].get('action_id')
                print(f"\nExtracted action_id: {action_id}")

            # Show field names
            doc_fields = tpl.get("document_fields", [])
            for doc in doc_fields:
                fields = doc.get("fields", [])
                print(f"Document fields: {[f.get('field_label') or f.get('field_name') for f in fields]}")

            # Also print all top-level keys in the template response
            print(f"\nTop-level keys in template: {list(tpl.keys())}")
        else:
            print(f"Could not fetch template: {detail_resp.text[:500]}")
    except Exception as e:
        print(f"Error fetching template details: {e}")

    if not action_id:
        print("ERROR: Could not fetch action_id from template. Cannot proceed.")
        return None

    # ── Step 2: Attempt createdocument ────────────────────────────────
    print("\n── Sending createdocument request ──")
    url = f"https://sign.zoho.in/api/v1/templates/{template_id}/createdocument"
    today_str = timezone.now().strftime("%b %d %Y")

    payload = {
        "data": json.dumps({
            "templates": {
                "request_name": f"TEST - Undertaking Sign-off - {name}",
                "actions": [
                    {
                        "action_id": action_id,
                        "role": "candidate",
                        "recipient_name": name,
                        "recipient_email": email,
                        "action_type": "SIGN",
                        "signing_order": 1,
                    }
                ],
                "field_data": {
                    "field_text_data": {
                        "Crafter": name,
                        "Crafter Code": "TEST-001",
                    },
                    "field_date_data": {
                        "Date": today_str,
                    }
                },
                "notes": "Test undertaking sign-off from Django shell.",
            }
        }),
        "is_quicksend": True,
    }

    print(f"Payload: {json.dumps(json.loads(payload['data']), indent=2)}")

    try:
        resp = requests.post(url, headers=headers, data=payload)
        print(f"\nResponse status: {resp.status_code}")
        print(f"Response body:\n{resp.text[:2000]}")

        if resp.status_code < 300:
            print("\n✅ SUCCESS — Document sent for signing!")
            return resp.json()
        else:
            print("\n❌ FAILED — See response body above for Zoho's error details.")
            return None
    except Exception as e:
        print(f"Request error: {e}")
        return None
