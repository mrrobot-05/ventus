"""Tests for idempotent corpus ingestion and chunk replacement."""

from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import TestCase

from apps.knowledge.models import Chunk, Document
from apps.knowledge.services import ingest_directory, search


class IngestTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    @staticmethod
    def write_document(directory: Path, filename: str, title: str, *, sections=2) -> Path:
        text = f"---\ntitle: {title}\ncategory: Policies\n---\n# {title}\n\nIntro line.\n"
        for number in range(sections):
            text += f"\n## Section {number + 1}\n\nDistinct {title} body {number}."
        path = directory / filename
        path.write_text(text, encoding="utf-8")
        return path

    def test_ingest_directory_creates_documents_and_chunks(self):
        self.write_document(self.directory, "refund notes.md", "Refund policy", sections=2)
        self.write_document(self.directory, "warranty.md", "Warranty coverage", sections=3)

        stats = ingest_directory(self.directory)
        self.assertEqual(stats.documents_created, 2)
        self.assertEqual(stats.documents_updated, 0)
        self.assertEqual(stats.documents_skipped, 0)
        self.assertEqual(stats.chunks_written, 7)
        self.assertEqual(Chunk.objects.count(), 7)
        self.assertEqual(Document.objects.count(), 2)
        self.assertEqual(
            list(Document.objects.values_list("slug", flat=True)),
            ["refund-notes", "warranty"],
        )
        document = Document.objects.get(slug="refund-notes")
        self.assertEqual(document.title, "Refund policy")
        self.assertEqual(document.category, "Policies")
        self.assertEqual(len(document.checksum), 64)
        self.assertEqual([chunk.ordinal for chunk in document.chunks.all()], [0, 1, 2])

    def test_reingest_skips_without_duplicate_chunks(self):
        self.write_document(self.directory, "refund.md", "Refund policy")
        self.write_document(self.directory, "warranty.md", "Warranty coverage", sections=3)
        first = ingest_directory(self.directory)

        second = ingest_directory(self.directory)
        self.assertEqual(second.documents_created, 0)
        self.assertEqual(second.documents_skipped, 2)
        self.assertEqual(second.chunks_written, 0)
        self.assertEqual(Chunk.objects.count(), first.chunks_written)

    def test_changed_document_replaces_its_chunks(self):
        self.write_document(self.directory, "refund.md", "Refund policy", sections=4)
        first = ingest_directory(self.directory)
        self.assertEqual(first.chunks_written, 5)  # Overview plus four sections.

        self.write_document(self.directory, "refund.md", "Refund policy", sections=2)
        second = ingest_directory(self.directory)
        self.assertEqual(second.documents_created, 0)
        self.assertEqual(second.documents_updated, 1)
        self.assertEqual(second.chunks_written, 3)
        document = Document.objects.get(slug="refund")
        self.assertEqual(document.chunks.count(), 3)
        self.assertEqual([chunk.ordinal for chunk in document.chunks.all()], [0, 1, 2])
        self.assertEqual(Chunk.objects.count(), 3)
        content = " ".join(chunk.content for chunk in document.chunks.all())
        self.assertNotIn("Distinct Refund policy body 3.", content)

    def test_missing_directory_raises(self):
        with self.assertRaises(FileNotFoundError):
            ingest_directory(self.directory / "missing")

    def test_deleting_a_chunk_removes_it_from_search(self):
        self.write_document(self.directory, "refund.md", "Refund policy", sections=2)
        ingest_directory(self.directory)
        hits = search("distinct", limit=10)
        self.assertEqual(len(hits), 2)

        document = Document.objects.get(slug="refund")
        chunk = document.chunks.get(ordinal=1)
        chunk_id = chunk.id
        chunk.delete()

        remaining = search("distinct", limit=10)
        self.assertEqual(len(remaining), 1)
        self.assertNotIn(chunk_id, [hit.chunk_id for hit in remaining])
