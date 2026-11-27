"""Liveness endpoint with a single database probe."""

from django.db import connection
from django.http import JsonResponse


def healthz(request):
    """Return 200 when the database answers, 503 when it does not."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        return JsonResponse(
            {"status": "degraded", "checks": {"database": "error"}},
            status=503,
        )
    return JsonResponse({"status": "ok", "checks": {"database": "ok"}})
