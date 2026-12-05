from django.contrib import admin
from django.urls import include, path

from .auth_views import LoginView, LogoutView, SessionView

urlpatterns = [
    path("api/auth/session/", SessionView.as_view()),
    path("api/auth/login/", LoginView.as_view()),
    path("api/auth/logout/", LogoutView.as_view()),
    path("admin/", admin.site.urls),
    path("api/tax-fetch/", include("payroll.features.tax_fetch.urls")),
    # Public API for client companies (Bearer API keys; see payroll/features/api_access).
    path("api/v1/", include("payroll.features.api_access.urls")),
    path("api/v1/", include("payroll.features.fetch_jobs.urls")),
    path("api-auth/", include("rest_framework.urls")),
]
# MEDIA_ROOT is intentionally not mounted here (tax files are private).
