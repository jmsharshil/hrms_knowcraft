import logging
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from wasender.services import get_remote_status, apply_session_status
from wasender.models import WasenderSession

logger = logging.getLogger(__name__)

class Command(BaseCommand):
    help = "Check Wasender WhatsApp session status and send a one-time alert when disconnected."

    def handle(self, *args, **options):
        try:
            status, payload = get_remote_status()
            apply_session_status(status, payload, source="health_check")
            WasenderSession.objects.filter(pk=1).update(last_checked_at=timezone.now())
            self.stdout.write(self.style.SUCCESS(f"Wasender session status: {status}"))
        except Exception as exc:
            WasenderSession.objects.update_or_create(pk=1, defaults={"last_checked_at": timezone.now(), "last_error": str(exc)})
            logger.exception("Wasender health check failed")
            raise CommandError(str(exc))
