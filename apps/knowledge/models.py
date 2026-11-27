"""Knowledge base models: authored documents and their searchable chunks."""

from django.db import models


class Document(models.Model):
    """An authored Markdown document in the support knowledge base."""

    slug = models.SlugField(max_length=80, unique=True)
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=80, blank=True)
    source_path = models.CharField(max_length=255, blank=True)
    checksum = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]

    def __str__(self) -> str:
        return self.title


class Chunk(models.Model):
    """A bounded piece of a document, indexed by the FTS5 mirror table."""

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="chunks")
    ordinal = models.PositiveIntegerField()
    heading = models.CharField(max_length=200, blank=True)
    content = models.TextField()

    class Meta:
        ordering = ["document", "ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["document", "ordinal"], name="unique_chunk_ordinal"),
        ]

    def __str__(self) -> str:
        return f"{self.document.title} · {self.heading or 'Overview'}"
