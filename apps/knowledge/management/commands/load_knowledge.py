"""Load authored Markdown policy documents into the knowledge base."""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.knowledge.models import Document
from apps.knowledge.services import ingest_directory


class Command(BaseCommand):
    help = "Idempotently ingest the authored knowledge corpus into SQLite FTS5."

    def add_arguments(self, parser):
        parser.add_argument(
            "--path",
            type=Path,
            default=None,
            help="Directory containing *.md files (default: BASE_DIR/knowledge).",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Delete all documents before loading the corpus.",
        )

    def handle(self, *args, **options):
        path = options["path"] or Path(settings.BASE_DIR) / "knowledge"
        if not path.is_dir():
            raise CommandError(f"Knowledge directory does not exist: {path}")

        if options["reset"]:
            Document.objects.all().delete()
            self.stdout.write("Knowledge base reset.")

        stats = ingest_directory(path)
        for status, filename, count in stats.files:
            self.stdout.write(f"{status}: {filename} ({count} chunks)")
        self.stdout.write(self.style.SUCCESS(stats.summary()))
