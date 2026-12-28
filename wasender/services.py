import hashlib
import hmac
import json
import logging
import requests
from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.utils import timezone
from django.urls import reverse
from .models import WasenderSession, WasenderEvent

logger = logging.getLogger(__name__)
ALERT_STATUSES = {"disconnected", "logged_out", "expired", "need_scan", "need_passkey"}


def _api_request(path, method="GET", payload=None, api_key=None):
    """Call Wasender using the same HTTP client stack as the existing sender.

    The previous urllib implementation was blocked by Wasender's Cloudflare
    layer (Error 1010 / browser_signature_banned). The existing WhatsApp sender
    already uses requests.Session successfully, so this monitor deliberately
    uses requests as well and keeps the API host configurable.
    """
    api_key = api_key or getattr(settings, "WASENDER_API_KEY", None)
    if not api_key:
        raise RuntimeError("WASENDER_API_KEY is not configured")
    base = getattr(settings, "WASENDER_API_BASE", "https://www.wasenderapi.com").rstrip("/")
    url = f"{base}/{path.lstrip('/')}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    # Reuse requests (also used by onboarding/utils/sender.py) rather than
    # urllib, whose Python-urllib User-Agent was rejected by Cloudflare.
    session = requests.Session()
    try:
        response = session.request(
            method=method.upper(),
            url=url,
            headers=headers,
            json=payload if payload is not None else None,
            timeout=20,
        )
        response.raise_for_status()
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"Wasender API returned non-JSON response (HTTP {response.status_code})"
            ) from exc
    except requests.HTTPError as exc:
        response = exc.response
        status_code = response.status_code if response is not None else "unknown"
        detail = response.text if response is not None else str(exc)
        try:
            error_payload = response.json() if response is not None else {}
        except ValueError:
            error_payload = {}

        if status_code == 403 and (
            error_payload.get("error_code") == 1010
            or error_payload.get("error_name") == "browser_signature_banned"
        ):
            raise RuntimeError(
                "Wasender Cloudflare blocked the monitoring request (Error 1010). "
                "The request did not reach the Wasender API; this is not evidence "
                "that the WhatsApp session is disconnected. Verify that this host "
                "uses the same outbound network/client access as the working "
                "WhatsApp sender, or ask Wasender support to allow the server IP. "
                f"Response: {detail[:500]}"
            ) from exc

        raise RuntimeError(
            f"Wasender API returned HTTP {status_code}: {detail[:500]}"
        ) from exc
    except requests.RequestException as exc:
        raise RuntimeError(f"Could not reach Wasender API: {exc}") from exc
    finally:
        session.close()


def get_remote_status():
    data = _api_request("/api/status")
    if isinstance(data.get("data"), dict):
        data = data["data"]
    return str(data.get("status", "unknown")).lower(), data


def send_alert_email(status, reconnect_url):
    recipients = getattr(settings, "WASENDER_ALERT_EMAILS", [])
    if isinstance(recipients, str):
        recipients = [x.strip() for x in recipients.split(",") if x.strip()]
    recipients = list(dict.fromkeys(recipients))
    if not recipients:
        raise RuntimeError("WASENDER_ALERT_EMAILS has no recipients")
    subject = f"Action required: WhatsApp session {status.replace('_', ' ')}"
    text = (
        "The Wasender WhatsApp session is not connected.\n\n"
        f"Current status: {status}\n"
        f"Detected at: {timezone.localtime():%d %b %Y, %I:%M %p %Z}\n\n"
        f"Reconnect WhatsApp: {reconnect_url}\n\n"
        "Open the link and follow the instructions to scan the QR code."
    )
    html = f"""<p>The Wasender WhatsApp session is <strong>{status.replace('_', ' ')}</strong>.</p>
<p>Detected at: {timezone.localtime():%d %b %Y, %I:%M %p %Z}</p>
<p><a href=\"{reconnect_url}\" style=\"display:inline-block;padding:12px 20px;background:#166534;color:#fff;text-decoration:none;border-radius:6px\">Reconnect WhatsApp</a></p>
<p>Open the page and scan the displayed QR code using WhatsApp &gt; Linked devices.</p>"""
    message = EmailMultiAlternatives(subject, text, settings.DEFAULT_FROM_EMAIL, to=recipients)
    message.attach_alternative(html, "text/html")
    message.send(fail_silently=False)


def _reconnect_url():
    token = signing.dumps({"purpose": "wasender_reconnect"}, salt="wasender-reconnect")
    path = reverse("wasender:reconnect", kwargs={"token": token})
    base = getattr(settings, "BACKEND_URL", "") or getattr(settings, "WASENDER_PUBLIC_BASE_URL", "")
    if not base:
        # Request-independent public URL; configure this explicitly in production.
        raise RuntimeError("Set WASENDER_PUBLIC_BASE_URL to the public HTTPS backend URL")
    return base.rstrip("/") + path


def apply_session_status(status, payload=None, source="webhook"):
    status = str(status or "unknown").lower()
    now = timezone.now()
    payload = payload or {}
    with transaction.atomic():
        state, _ = WasenderSession.objects.select_for_update().get_or_create(pk=1)
        previous = state.status
        WasenderEvent.objects.create(event=source, status=status, payload=payload)
        state.status = status
        state.last_event_at = now
        state.last_checked_at = now if source == "health_check" else state.last_checked_at
        state.last_error = ""
        should_alert = status in ALERT_STATUSES and (not state.incident_active or state.alert_sent_at is None)
        if status == "connected":
            state.last_connected_at = now
            state.incident_active = False
            state.alert_sent_at = None
            state.disconnected_at = None
        elif status in ALERT_STATUSES:
            state.incident_active = True
            state.disconnected_at = state.disconnected_at or now
            if should_alert:
                state.alert_sent_at = now
        state.save()

    if should_alert:
        try:
            send_alert_email(status, _reconnect_url())
        except Exception as exc:
            logger.exception("Wasender alert email failed")
            WasenderSession.objects.filter(pk=1).update(alert_sent_at=None, last_error=str(exc))
            return False
    return True


def verify_webhook_signature(raw_body, supplied_signature):
    """Wasender documents X-Webhook-Signature as the configured secret itself."""
    secret = getattr(settings, "WASENDER_WEBHOOK_SECRET", None)
    if not secret or not supplied_signature:
        return False
    return hmac.compare_digest(str(secret).strip(), str(supplied_signature).strip())


def start_reconnect():
    session_id = getattr(settings, "WASENDER_SESSION_ID", None)
    if not session_id:
        raise RuntimeError("WASENDER_SESSION_ID is not configured")
    pat = getattr(settings, "WASENDER_PERSONAL_ACCESS_TOKEN", None)
    if not pat:
        raise RuntimeError(
            "WASENDER_PERSONAL_ACCESS_TOKEN is not configured. "
            "Generate a Personal Access Token in Wasender profile settings and set it in .env."
        )
    result = _api_request(
        f"/api/whatsapp-sessions/{session_id}/connect",
        method="POST",
        payload={"linkMethod": "qr"},
        api_key=pat,
    )
    return result


def get_qr_code():
    session_id = getattr(settings, "WASENDER_SESSION_ID", None)
    if not session_id:
        raise RuntimeError("WASENDER_SESSION_ID is not configured")
    pat = getattr(settings, "WASENDER_PERSONAL_ACCESS_TOKEN", None)
    if not pat:
        raise RuntimeError(
            "WASENDER_PERSONAL_ACCESS_TOKEN is not configured. "
            "Generate a Personal Access Token in Wasender profile settings and set it in .env."
        )
    result = _api_request(
        f"/api/whatsapp-sessions/{session_id}/qrcode",
        api_key=pat,
    )
    if isinstance(result.get("data"), dict):
        result = result["data"]
    return result.get("qrCode") or result.get("qrcode") or result.get("qr_code")
