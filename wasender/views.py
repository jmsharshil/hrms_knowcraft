import base64
import io
import json
import logging
from django.conf import settings
from django.core import signing
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from .models import WasenderSession
from .services import apply_session_status, verify_webhook_signature, get_remote_status, start_reconnect, get_qr_code

logger = logging.getLogger(__name__)

@csrf_exempt
@require_POST
def webhook(request):
    raw = request.body
    if not verify_webhook_signature(raw, request.headers.get("X-Webhook-Signature", "")):
        return JsonResponse({"detail": "Invalid webhook signature"}, status=401)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"detail": "Invalid JSON"}, status=400)
    if payload.get("event") != "session.status":
        return JsonResponse({"received": True, "ignored": True})
    data = payload.get("data") or {}
    status = data.get("status") or payload.get("status")
    if not status:
        return JsonResponse({"detail": "Missing session status"}, status=400)
    expected_session = str(getattr(settings, "WASENDER_SESSION_ID", "") or "")
    incoming_session = str(payload.get("sessionId") or data.get("session_id") or data.get("sessionId") or "")
    # Some Wasender deployments send the session API key rather than the numeric dashboard ID.
    configured_key = str(getattr(settings, "WASENDER_API_KEY", "") or "")
    if expected_session and incoming_session and incoming_session not in {expected_session, configured_key}:
        return JsonResponse({"received": True, "ignored": True, "reason": "different session"})
    apply_session_status(status, payload, source="webhook")
    return JsonResponse({"received": True})


def _valid_token(token):
    try:
        data = signing.loads(token, salt="wasender-reconnect", max_age=getattr(settings, "WASENDER_RECONNECT_TOKEN_EXPIRY", 86400))
        return data.get("purpose") == "wasender_reconnect"
    except signing.BadSignature:
        return False

@require_GET
def reconnect_page(request, token):
    if not _valid_token(token):
        return HttpResponse("This reconnection link is invalid or expired. Please use the latest notification email.", status=403)
    return render(request, "wasender/reconnect.html", {"token": token})

@csrf_exempt
@require_POST
def reconnect_start(request, token):
    if not _valid_token(token):
        return JsonResponse({"detail": "Invalid or expired link"}, status=403)
    try:
        result = start_reconnect()
        qr = result.get("data", {}).get("qrCode") if isinstance(result, dict) else None
        if not qr:
            qr = get_qr_code()
        if not qr:
            return JsonResponse({"detail": "Wasender did not return a QR code. Check session status and try again.", "response": result}, status=502)
        # Convert the raw WhatsApp QR string into a locally rendered PNG.
        import qrcode
        image = qrcode.make(qr)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        image_data = base64.b64encode(buffer.getvalue()).decode("ascii")
        return JsonResponse({"success": True, "qr_image": f"data:image/png;base64,{image_data}", "message": "Scan this QR code from WhatsApp > Linked devices."})
    except Exception as exc:
        logger.exception("Wasender reconnect initiation failed")
        return JsonResponse({"detail": str(exc)}, status=502)

@require_GET
def reconnect_status(request, token):
    if not _valid_token(token):
        return JsonResponse({"detail": "Invalid or expired link"}, status=403)
    try:
        status, raw = get_remote_status()
        apply_session_status(status, raw, source="reconnect_page_check")
        return JsonResponse({"status": status, "connected": status == "connected"})
    except Exception as exc:
        return JsonResponse({"status": "unknown", "detail": str(exc)}, status=502)
