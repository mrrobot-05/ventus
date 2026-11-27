"""Tests for the pure Markdown parsing and chunking helpers."""

from django.test import SimpleTestCase

from apps.knowledge.chunking import chunk_markdown, parse_document, slugify_filename


class ParseDocumentTests(SimpleTestCase):
    def test_front_matter_is_parsed_and_body_is_stripped(self):
        text = (
            "---\ntitle: Refund policy\ncategory: Policies\n---\n# Refund policy\n\nBody text.  \n"
        )
        metadata, body = parse_document(text)
        self.assertEqual(metadata, {"title": "Refund policy", "category": "Policies"})
        self.assertEqual(body, "# Refund policy\n\nBody text.")

    def test_document_without_front_matter_returns_empty_metadata(self):
        metadata, body = parse_document("  Just a body.\n\n")
        self.assertEqual(metadata, {})
        self.assertEqual(body, "Just a body.")


class ChunkMarkdownTests(SimpleTestCase):
    def test_intro_and_sections_keep_their_headings(self):
        body = (
            "# Refund policy\n\n"
            "An introduction paragraph.\n\n"
            "## Refund window\n"
            "Appliances have thirty days.\n\n"
            "## Exclusions\n"
            "Commercial use is excluded.\n"
        )
        chunks = chunk_markdown(body)
        self.assertEqual(
            [chunk.heading for chunk in chunks], ["Overview", "Refund window", "Exclusions"]
        )
        self.assertIn("An introduction paragraph.", chunks[0].content)
        self.assertNotIn("# Refund policy", chunks[0].content)
        self.assertIn("Appliances have thirty days.", chunks[1].content)
        self.assertIn("Commercial use is excluded.", chunks[2].content)

    def test_long_section_splits_into_chunks_under_the_cap(self):
        paragraph = "A policy sentence about refunds and windows. " * 8
        body = "## Refund window\n\n" + "\n\n".join(paragraph.strip() for _ in range(6))
        chunks = chunk_markdown(body, max_chars=400)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(chunk.heading == "Refund window" for chunk in chunks))
        self.assertTrue(all(0 < len(chunk.content) <= 400 for chunk in chunks))

    def test_single_long_sentence_is_hard_split_within_the_slack(self):
        body = "## Claims\n\n" + "word " * 500
        chunks = chunk_markdown(body, max_chars=200)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk.content) <= 400 for chunk in chunks))

    def test_blank_sections_are_dropped(self):
        body = "## Empty\n\n## Filled\n\nActual content."
        chunks = chunk_markdown(body)
        self.assertEqual([chunk.heading for chunk in chunks], ["Filled"])


class SlugifyTests(SimpleTestCase):
    def test_slugify_filename(self):
        self.assertEqual(slugify_filename("Refund Policy"), "refund-policy")
        self.assertEqual(slugify_filename("  FAQ__v2.0!!  "), "faq-v2-0")
