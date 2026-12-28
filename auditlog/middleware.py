"""
Middleware that captures every API request/response and creates an AuditLog entry.

Design goals:
  - Zero impact on existing view code (fully decoupled).
  - Lightweight: only creates a DB row; blob upload is deferred to a background task.
  - Sanitises sensitive fields (passwords, tokens, pins) from request bodies.
"""

import json
import logging
from django.utils import timezone
from django.conf import settings

logger = logging.getLogger(__name__)

# Paths that should NOT be audited (health checks, static, admin, etc.)
EXCLUDED_PATH_PREFIXES = (
    "/admin/",
    "/static/",
    "/favicon.ico",
    "/api/accounts/set-pin/",
)

# New V2 candidate annexure endpoints must be tagged with proper target
CANDIDATE_ANNEXURE_PATHS = ("/candidate-annexure/",)

# HTTP method → action mapping
METHOD_ACTION_MAP = {
    "GET": "READ",
    "HEAD": "READ",
    "OPTIONS": "READ",
    "POST": "CREATE",
    "PUT": "UPDATE",
    "PATCH": "UPDATE",
    "DELETE": "DELETE",
}

# Keys whose values should be redacted from the stored request body
SENSITIVE_KEYS = {
    "password", "pin", "token", "refresh", "access",
    "authorization", "secret", "api_key", "credit_card",
}


def _sanitise_body(raw_body: str, max_len: int = 4000) -> str:
    """Remove sensitive values and truncate the request body."""
    if not raw_body:
        return ""
    try:
        data = json.loads(raw_body)
        if isinstance(data, dict):
            for key in list(data.keys()):
                if key.lower() in SENSITIVE_KEYS:
                    data[key] = "***REDACTED***"
        sanitised = json.dumps(data, default=str)
    except (json.JSONDecodeError, TypeError):
        sanitised = raw_body

    return sanitised[:max_len]


def _determine_action(method: str, path: str, status_code: int) -> str:
    """Determine the action type, with special cases for login/logout and candidate approval."""
    if "/login/" in path:
        return "LOGIN"
    if "/logout/" in path:
        return "LOGOUT"
    # New V2 candidate annexure decision flow uses dedicated action
    if "/candidate-annexure/" in path and "/decision/" in path and method in ("POST", "PATCH"):
        return "CANDIDATE_APPROVAL"
    if method == "POST" and status_code in (200, 201):
        return "CREATE"
    return METHOD_ACTION_MAP.get(method, "OTHER")


def _determine_target(path: str, method: str = "", status_code: int = 0) -> tuple[str, str, str]:
    """
    Return (target_model, target_id, action_override).
    For all /candidate-annexure/<token>/* paths we tag with CandidateAnnexureDecision
    and extract the token as target_id. Decision POST/PATCH uses CANDIDATE_APPROVAL.
    """
    if any(p in path for p in CANDIDATE_ANNEXURE_PATHS):
        import re
        # Extract token from e.g. /api/onboarding/candidate-annexure/abc123/decision/
        token_match = re.search(r"/candidate-annexure/([^/]+)", path)
        token = token_match.group(1) if token_match else ""
        model = "onboarding.CandidateAnnexureDecision"
        action_override = "CANDIDATE_APPROVAL" if "/decision/" in path and method in ("POST", "PATCH") else ""
        return model, token, action_override

    # Existing patterns (add more as needed)
    if "salary-annexure" in path.lower():
        return "onboarding.SalaryAnnexure", "", ""
    if "jobapplication" in path.lower() or "application/" in path:
        return "onboarding.JobApplication", "", ""

    return "", "", ""


class AuditLogMiddleware:
    """
    Intercepts every request and, after the response is generated,
    persists an AuditLog entry in the database.

    We intentionally do *not* wrap the view call itself (no try/except
    around get_response) so that any exception propagates normally and
    Django's error handling is unaffected.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # ---------- pre-processing (before view) ----------
        # Save a reference to the request body *before* it may be consumed.
        request_body = ""
        content_type = getattr(request, "content_type", "") or ""
        if request.method in ("POST", "PUT", "PATCH") and "json" in content_type:
            try:
                request_body = request.body.decode("utf-8") if request.body else ""
            except Exception:
                request_body = ""

        # Let the view execute normally
        response = self.get_response(request)

        # ---------- post-processing (after view) ----------
        self._create_log_entry(request, response, request_body)
        return response

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _create_log_entry(self, request, response, request_body: str):
        """Build and save a single AuditLog row."""
        path = request.path

        # Skip excluded paths
        for prefix in EXCLUDED_PATH_PREFIXES:
            if path.startswith(prefix):
                return

        # Only audit /api/ paths
        if not path.startswith("/api/"):
            return

        # Resolve user
        user = getattr(request, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            user = None

        # HTTP method & status
        method = request.method
        status_code = getattr(response, "status_code", None)

        # For login requests, try to resolve user from response or email in body
        if user is None and "/login/" in path and status_code == 200:
            # Try to get user email from the request body
            try:
                body_data = json.loads(request_body) if request_body else {}
                login_email = body_data.get("email", "")
                if login_email:
                    from accounts.models import User as UserModel
                    user = UserModel.objects.filter(email=login_email).first()
            except Exception:
                pass

        # Resolve company
        company = getattr(user, "company", None) if user else None

        # Determine action and target
        action = _determine_action(method, path, status_code)
        target_model, target_id, action_override = _determine_target(path, method, status_code)
        if action_override:
            action = action_override

        # Endpoint name (DRF sets this on the view)
        endpoint_name = ""
        view_func = getattr(request, "_audit_view_name", None)
        if not view_func:
            resolver_match = getattr(request, "resolver_match", None)
            if resolver_match:
                view_func = resolver_match.view_name
        endpoint_name = str(view_func or "")[:255]

        # Query params
        query_params = ""
        if request.META.get("QUERY_STRING"):
            query_params = request.META["QUERY_STRING"][:2000]

        # IP address - strip port if present (e.g., "122.170.55.74:59596" -> "122.170.55.74")
        ip_address = (
            request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
            or request.META.get("HTTP_X_REAL_IP")
            or request.META.get("REMOTE_ADDR")
        )
        
        # Remove port number if present (PostgreSQL inet type doesn't accept ports)
        if ip_address and ":" in ip_address:
            # Handle both IPv4 ("1.2.3.4:1234") and IPv6 ("[::1]:1234") formats
            if ip_address.startswith("["):
                # IPv6 format: [::1]:1234
                ip_address = ip_address.split("]")[0].lstrip("[")
            else:
                # IPv4 format: 1.2.3.4:1234
                ip_address = ip_address.split(":")[0]
        
        ip_address = ip_address or None

        # User-Agent
        user_agent = request.META.get("HTTP_USER_AGENT", "")[:1000]

        # Sanitised request body
        sanitised_body = _sanitise_body(request_body)

        # Response summary (keep it small)
        response_summary = ""
        if hasattr(response, "data") and isinstance(response.data, dict):
            # Only keep top-level keys + a count hint
            try:
                summary_keys = list(response.data.keys())[:10]
                response_summary = json.dumps(
                    {k: type(response.data[k]).__name__ for k in summary_keys},
                    default=str,
                )[:1500]
            except Exception:
                pass

        # Import here to avoid circular imports at module level
        from .models import AuditLog

        try:
            log_entry = AuditLog.objects.create(
                user=user,
                company=company,
                action=action,
                method=method,
                path=path,
                endpoint_name=endpoint_name,
                status_code=status_code,
                query_params=query_params,
                request_body=sanitised_body,
                response_summary=response_summary,
                ip_address=ip_address,
                user_agent=user_agent,
                target_model=target_model,
                target_id=target_id,
                timestamp=timezone.now(),
            )

            # Also upload to blob storage immediately as fallback
            # This ensures logs are saved even if background task doesn't run
            try:
                from .blob_service import upload_log_file
                from datetime import date as date_type
                
                company_name = company.name if company else "Unknown_Company"
                user_name = user.name if user else "Anonymous"
                log_date = timezone.now().date()
                
                # Serialize the log entry
                log_dict = {
                    "id": str(log_entry.id),
                    "user_id": str(log_entry.user_id) if log_entry.user_id else None,
                    "user_email": log_entry.user.email if log_entry.user else None,
                    "user_name": log_entry.user.name if log_entry.user else None,
                    "user_role": log_entry.user.role if log_entry.user else None,
                    "company_id": str(log_entry.company_id) if log_entry.company_id else None,
                    "action": log_entry.action,
                    "method": log_entry.method,
                    "path": log_entry.path,
                    "endpoint_name": log_entry.endpoint_name,
                    "status_code": log_entry.status_code,
                    "query_params": log_entry.query_params,
                    "request_body": log_entry.request_body,
                    "response_summary": log_entry.response_summary,
                    "ip_address": log_entry.ip_address,
                    "user_agent": log_entry.user_agent,
                    "target_model": log_entry.target_model,
                    "target_id": log_entry.target_id,
                    "timestamp": log_entry.timestamp.strftime("%Y-%m-%d %H:%M:%S") if log_entry.timestamp else "",
                }
                
                # Upload immediately
                upload_log_file(company_name, user_name, log_date, [log_dict])
                
                # Mark as flushed since we already uploaded
                log_entry.flushed_to_blob = True
                log_entry.save(update_fields=['flushed_to_blob'])
                
            except Exception as blob_err:
                # Don't fail the request if blob upload fails
                # Background task will handle it later
                logger.debug(f"Immediate blob upload failed (will retry later): {str(blob_err)}")
                
        except Exception:
            # Must never break the actual request/response cycle
            logger.exception("Failed to create AuditLog entry for %s %s", method, path)
