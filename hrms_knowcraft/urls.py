"""
URL configuration for hrms_knowcraft project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from accounts import views
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', views.home, name='home'),
    path('api/accounts/', include('accounts.urls')),
    path('api/', include('onboarding.urls')),
    path('api/mrf/', include('mrf.urls')),
    path('api/', include('jobs.urls')),
    path("api/slots/", include("slots.urls")),
    path("api/booking/", include("booking.urls")),
    path('api/',include('support.urls')),
    path('api/dashboard/', include('dashboard.urls')),
    path('api/bgv/', include('bgv.urls')),
    path('api/audit-logs/', include('auditlog.urls')),
    path('api/scheduler/', include('scheduler.urls')),
    path('api/wasender/', include('wasender.urls')),
]
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)