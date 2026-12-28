from django.db import models

class WasenderSession(models.Model):
    """Current state for the single configured Wasender WhatsApp session."""
    status = models.CharField(max_length=32, default="unknown", db_index=True)
    last_connected_at = models.DateTimeField(null=True, blank=True)
    disconnected_at = models.DateTimeField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_event_at = models.DateTimeField(null=True, blank=True)
    alert_sent_at = models.DateTimeField(null=True, blank=True)
    incident_active = models.BooleanField(default=False)
    last_error = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Wasender session state"

    def __str__(self):
        return f"Wasender session: {self.status}"

class WasenderEvent(models.Model):
    event = models.CharField(max_length=80)
    status = models.CharField(max_length=32, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at"]
