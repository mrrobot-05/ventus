"""Tests for the load_knowledge management command."""

from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.knowledge.models import Chunk, Document
from apps.knowledge.services import search


class LoadKnowledgeCommandTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.stdout = StringIO()

    @staticmethod
    def write_document(directory: Path, filename: str, title: str, *, sections=2) -> None:
        body = f"---\ntitle: {title}\ncategory: Policies\n---\n# {title}\n\nIntro.\n"
        for number in range(sections):
            body += f"\n## Section {number + 1}\n\nRefund window detail {number}."
        (directory / filename).write_text(body, encoding="utf-8")

    def load(self, *args):
        call_command("load_knowledge", *args, stdout=self.stdout)
        return self.stdout.getvalue()

    def test_command_is_idempotent(self):
        self.write_document(self.directory, "refund.md", "Refund policy")
        self.write_document(self.directory, "warranty.md", "Warranty coverage", sections=3)

        first = self.load("--path", str(self.directory))
        self.assertIn("created: refund.md (3 chunks)", first)
        self.assertIn("2 created, 0 updated, 0 skipped; 7 chunks written.", first)
        chunk_count = Chunk.objects.count()

        self.stdout = StringIO()
        second = self.load("--path", str(self.directory))
        self.assertIn("skipped: refund.md", second)
        self.assertIn("0 created, 0 updated, 2 skipped; 0 chunks written.", second)
        self.assertEqual(Chunk.objects.count(), chunk_count)

    def test_reset_rebuilds_the_corpus(self):
        self.write_document(self.directory, "refund.md", "Refund policy")
        self.load("--path", str(self.directory))
        self.write_document(self.directory, "warranty.md", "Warranty coverage", sections=3)

        output = self.load("--path", str(self.directory), "--reset")
        self.assertIn("Knowledge base reset.", output)
        self.assertEqual(Document.objects.count(), 2)
        self.assertEqual(Chunk.objects.count(), 7)

    def test_missing_directory_raises_command_error(self):
        missing = self.directory / "does-not-exist"
        with self.assertRaises(CommandError) as caught:
            self.load("--path", str(missing))
        self.assertIn("Knowledge directory does not exist", str(caught.exception))

    def test_shipped_corpus_loads_and_is_searchable(self):
        output = self.load()
        self.assertIn("5 created, 0 updated, 0 skipped", output)
        self.assertEqual(Document.objects.count(), 5)
        hits = search("refund window")
        self.assertTrue(hits)
        self.assertEqual(hits[0].title, "Refund policy")
        self.assertEqual((Path(settings.BASE_DIR) / "knowledge" / "refunds.md").is_file(), True)
