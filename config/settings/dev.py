"""Local development settings."""

from config.settings.base import *  # noqa: F403
from config.settings.base import env_list

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"] + env_list("DJANGO_ALLOWED_HOSTS")
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
