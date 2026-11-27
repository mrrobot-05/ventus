"""Root URL configuration for Ventus Support."""

from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.shortcuts import render
from django.urls import include, path

from config.health import healthz


def home(request):
    """Render the branded landing page."""
    return render(request, "home.html")


urlpatterns = [
    path("", home, name="home"),
    path("healthz/", healthz, name="healthz"),
    path("orders/", include("apps.catalog.urls")),
    path("orders/<str:reference>/chat/", include("apps.conversations.urls")),
    path("console/", include("apps.console.urls")),
    path("admin/", admin.site.urls),
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(template_name="registration/login.html"),
        name="login",
    ),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
]
