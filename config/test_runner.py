"""Test runner that keeps the suite fast without weakening real password hashing.

The fast hasher is applied only while tests run; production and development
continue to use Django's default, secure password hasher.
"""

from django.conf import settings
from django.test.runner import DiscoverRunner


class FastHashDiscoverRunner(DiscoverRunner):
    """Use a fast password hasher for tests only."""

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
