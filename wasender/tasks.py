import logging
from django.conf import settings
from django.utils import timezone
from .models import WasenderSession
from .services import get_remote_status, apply_session_status

logger = logging.getLogger(__name__)

def run_wasender_health_check():
    """Fallback monitor invoked by the project's persistent TaskScheduler."""
    if not getattr(settings, "WASENDER_MONITORING_ENABLED", False):
        logger.info("Wasender monitoring is disabled by configuration")
        return "disabled"
    try:
        status, payload = get_remote_status()
        apply_session_status(status, payload, source="health_check")
        WasenderSession.objects.filter(pk=1).update(last_checked_at=timezone.now())
        logger.info("Wasender health check completed: %s", status)
        return status
    except Exception as exc:
        logger.exception("Wasender health check failed; the recurring check will continue")
        WasenderSession.objects.update_or_create(
            pk=1,
            defaults={"last_checked_at": timezone.now(), "last_error": str(exc)},
        )
        # Return a non-False value so the persistent scheduler keeps the
        # recurring monitor alive even during a temporary Wasender outage.
        return "error"
