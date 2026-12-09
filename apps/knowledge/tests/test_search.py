"""Tests for FTS5 retrieval, its fallback and excerpt formatting."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.db import DatabaseError
from django.test import TestCase

from apps.knowledge.models import Document
from apps.knowledge.services import _fallback_search, format_hits, ingest_directory, search

REFUND_DOC = """# Refund policy

## Refund window
Appliances have a 30-day refund window from delivery. Accessories have seven days.

## Refund window exceptions
Installation is never refundable. A pending refund request blocks another one.
"""

WARRANTY_DOC = """# Warranty coverage

## Compressor warranty
The compressor has five-year parts coverage under this warranty.

## Coverage limits
Manufacturing defects are covered for twenty-four months.
"""

# The category is deliberately shouty: exclusion must be case-insensitive.
INTERNAL_DOC = """---
title: Internal guidance
category: INTERNAL
---
# Internal guidance

## Refund window exceptions
The quixotic window exceptions are secret internal guidance.
"""

POLICIES_DOC = """---
title: Customer refund policy
category: Policies
---
# Customer refund policy

## Refund window
Appliances have a thirty-day refund window. The quixotic window is thirty days.
"""

DELIVERY_DOC = """# Delivery and tracking

## Dispatch
Orders dispatch within two business days through Bluedart and Delhivery.

## Traces
Raise a carrier trace when a shipment is five days late.
"""


class _BrokenCursor:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, *args):
        raise DatabaseError("FTS5 unavailable")

    def fetchall(self):
        return []


class _BrokenConnection:
    def cursor(self):
        return _BrokenCursor()


class SearchTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        (directory / "refund.md").write_text(REFUND_DOC, encoding="utf-8")
        (directory / "warranty.md").write_text(WARRANTY_DOC, encoding="utf-8")
        (directory / "delivery.md").write_text(DELIVERY_DOC, encoding="utf-8")
        ingest_directory(directory)

    def test_refund_window_ranks_the_refund_document_first(self):
        hits = search("refund window")
        self.assertTrue(hits)
        self.assertEqual(hits[0].title, "Refund policy")
        self.assertEqual(hits[0].heading, "Refund window")

    def test_compressor_warranty_finds_the_warranty_document(self):
        hits = search("compressor warranty")
        self.assertTrue(hits)
        self.assertTrue(all(hit.title == "Warranty coverage" for hit in hits))

    def test_punctuation_heavy_query_does_not_raise(self):
        hits = search('"refund" (30 days)??')
        self.assertIsInstance(hits, list)

    def test_empty_and_stopword_only_queries_return_nothing(self):
        self.assertEqual(search(""), [])
        self.assertEqual(search("   "), [])
        self.assertEqual(search("the and for with this"), [])

    def test_limit_is_respected(self):
        self.assertEqual(len(search("refund window", limit=1)), 1)
        self.assertEqual(len(search("refund window", limit=10)), 2)

    def _ingest_internal_and_policies_docs(self):
        """Ingest one Internal and one Policies doc sharing a query term."""
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / "internal.md").write_text(INTERNAL_DOC, encoding="utf-8")
            (directory / "policies.md").write_text(POLICIES_DOC, encoding="utf-8")
            ingest_directory(directory)
        # Guard against the fixture silently meaning something else: the
        # internal document really is stored, under a shouty category.
        self.assertEqual(Document.objects.get(slug="internal").category, "INTERNAL")
        self.assertEqual(Document.objects.get(slug="policies").category, "Policies")

    def test_internal_documents_are_excluded_from_fts_search(self):
        self._ingest_internal_and_policies_docs()

        # Only the two documents above contain "quixotic", so the refusal
        # to return the internal one is the only thing being measured.
        hits = search("quixotic", limit=10)

        self.assertEqual([hit.title for hit in hits], ["Customer refund policy"])
        self.assertNotIn("secret internal", " ".join(hit.snippet for hit in hits))

    def test_internal_documents_are_excluded_from_fallback_search(self):
        self._ingest_internal_and_policies_docs()

        hits = _fallback_search(["quixotic"], 10)
        self.assertEqual([hit.title for hit in hits], ["Customer refund policy"])

        # The fallback reached through search() itself (FTS unavailable)
        # applies the same exclusion.
        with patch("apps.knowledge.services.connection", _BrokenConnection()):
            hits = search("quixotic", limit=10)
        self.assertEqual([hit.title for hit in hits], ["Customer refund policy"])

    def test_fallback_search_returns_hits(self):
        hits = _fallback_search(["refund", "window"], 3)
        self.assertTrue(hits)
        self.assertTrue(all(hit.title == "Refund policy" for hit in hits))
        self.assertTrue(all(hit.rank == 0.0 for hit in hits))
        self.assertTrue(all(hit.snippet for hit in hits))

    def test_search_uses_fallback_when_fts_raises_database_error(self):
        with patch("apps.knowledge.services.connection", _BrokenConnection()):
            hits = search("refund window")
        self.assertTrue(hits)
        self.assertEqual(hits[0].title, "Refund policy")

    def test_format_hits_includes_title_and_heading(self):
        block = format_hits(search("refund window", limit=1))
        self.assertIn("[1] Refund policy — Refund window", block)
        self.assertIn("30-day", block)
        self.assertIn("[refund]", block)
        self.assertEqual(format_hits([]), "No matching policy excerpts were found.")
