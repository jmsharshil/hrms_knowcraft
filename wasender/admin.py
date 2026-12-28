from django.contrib import admin
from .models import WasenderSession, WasenderEvent

@admin.register(WasenderSession)
class WasenderSessionAdmin(admin.ModelAdmin):
    list_display = ("status", "incident_active", "last_connected_at", "disconnected_at", "last_checked_at", "updated_at")
    readonly_fields = tuple(f.name for f in WasenderSession._meta.fields)

@admin.register(WasenderEvent)
class WasenderEventAdmin(admin.ModelAdmin):
    list_display = ("event", "status", "received_at")
    readonly_fields = ("event", "status", "payload", "received_at")
