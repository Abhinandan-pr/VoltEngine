"""Root URL configuration for VoltEngine RMS."""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("rms.urls")),
]
