"""System check warning when SQLite FTS5 is not compiled into the database."""

from django.core.checks import Tags, Warning, register
from django.db import DatabaseError, connection

FTS5_WARNING = Warning(
    "SQLite FTS5 is unavailable; knowledge retrieval will use the slower icontains fallback.",
    id="knowledge.W001",
)


@register(Tags.database)
def check_fts5(app_configs=None, **kwargs):
    """Probe FTS5 with a temporary table and clean it up immediately."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("CREATE VIRTUAL TABLE temp.fts5_probe USING fts5(x)")
    except DatabaseError:
        return [FTS5_WARNING]

    try:
        with connection.cursor() as cursor:
            cursor.execute("DROP TABLE IF EXISTS temp.fts5_probe")
    except DatabaseError:
        pass
    return []
