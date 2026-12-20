from django.urls import path
from . import views

app_name = "wasender"
urlpatterns = [
    path("webhook/", views.webhook, name="webhook"),
    path("reconnect/<str:token>/", views.reconnect_page, name="reconnect"),
    path("reconnect/<str:token>/start/", views.reconnect_start, name="reconnect-start"),
    path("reconnect/<str:token>/status/", views.reconnect_status, name="reconnect-status"),
]
