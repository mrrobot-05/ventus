"""Ingestion and retrieval services for the authored knowledge corpus."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from django.db import DatabaseError, connection, transaction
from django.db.models import Q

from apps.knowledge.chunking import ChunkData, chunk_markdown, parse_document, slugify_filename
from apps.knowledge.models import Chunk, Document

STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "this",
        "that",
        "are",
        "was",
        "you",
        "your",
        "our",
        "not",
        "can",
        "how",
        "what",
        "when",
        "why",
    }
)
"""Words that carry no search value in a support question."""

_TOKEN = re.compile(r"[A-Za-z0-9]+")
_H1 = re.compile(r"^#\s+(.+)$", re.MULTILINE)

INTERNAL_CATEGORY = "internal"
"""``Document.category`` value, compared case-insensitively, that ``search``
withholds by default; see ``search`` for why."""


@dataclass
class IngestStats:
    documents_created: int = 0
    documents_updated: int = 0
    documents_skipped: int = 0
    chunks_written: int = 0
    files: list[tuple[str, str, int]] = field(default_factory=list)
    """Per-file ``(status, filename, chunk count)`` rows for command output."""

    def summary(self) -> str:
        return (
            f"{self.documents_created} created, {self.documents_updated} updated, "
            f"{self.documents_skipped} skipped; {self.chunks_written} chunks written."
        )


@dataclass(frozen=True)
class SearchHit:
    chunk_id: int
    title: str
    heading: str
    snippet: str
    rank: float


def ingest_file(path: Path) -> tuple[str, int]:
    """Ingest one Markdown file, returning ``(status, chunk count)``.

    A document whose checksum is unchanged is skipped, so re-ingesting the
    same corpus is idempotent. Changed documents replace their chunks in one
    transaction with the metadata update.
    """
    path = Path(path)
    raw = path.read_text(encoding="utf-8")
    checksum = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    stem = path.stem
    slug = slugify_filename(stem)
    metadata, body = parse_document(raw)

    h1 = _H1.search(body)
    title = metadata.get("title", "").strip() or (h1.group(1).strip() if h1 else "") or stem
    category = metadata.get("category", "").strip()
    source_path = str(path)
    chunks: list[ChunkData] = chunk_markdown(body)

    with transaction.atomic():
        document, created = Document.objects.get_or_create(
            slug=slug,
            defaults={
                "title": title,
                "category": category,
                "source_path": source_path,
                "checksum": checksum,
            },
        )

        if not created and document.checksum == checksum:
            if document.source_path != source_path:
                document.source_path = source_path
                document.save(update_fields=["source_path"])
            return "skipped", document.chunks.count()

        document.title = title
        document.category = category
        document.source_path = source_path
        document.checksum = checksum
        document.save()
        document.chunks.all().delete()
        Chunk.objects.bulk_create(
            Chunk(
                document=document,
                ordinal=ordinal,
                heading=chunk.heading,
                content=chunk.content,
            )
            for ordinal, chunk in enumerate(chunks)
        )
        return ("created" if created else "updated"), len(chunks)


def ingest_directory(path: Path) -> IngestStats:
    """Ingest every ``*.md`` file in a directory, sorted by filename."""
    path = Path(path)
    if not path.is_dir():
        raise FileNotFoundError(f"Knowledge directory does not exist: {path}")

    stats = IngestStats()
    for file in sorted(path.glob("*.md")):
        status, count = ingest_file(file)
        state = {
            "created": "documents_created",
            "updated": "documents_updated",
            "skipped": "documents_skipped",
        }[status]
        setattr(stats, state, getattr(stats, state) + 1)
        if status != "skipped":
            stats.chunks_written += count
        stats.files.append((status, file.name, count))
    return stats


def search(query: str, limit: int = 3, *, include_internal: bool = False) -> list[SearchHit]:
    """Retrieve chunk excerpts with FTS5, or a simple icontains fallback.

    Documents filed under the ``Internal`` category (case-insensitive) are
    excluded by default on both the FTS5 and the fallback path. Retrieved
    excerpts are fed back to the support agent, and the resulting tool
    results are persisted as trace events that the customer chat stream can
    show, so an internal excerpt must not be retrievable by the only caller
    that exists today (the support agent's ``search_knowledge`` tool). The
    exclusion is applied in the query, before ``LIMIT``, so a withheld chunk
    never consumes a slot another hit could have taken. Pass
    ``include_internal=True`` only deliberately, from a caller whose results
    cannot reach a customer; the safe default is closed so future callers do
    not leak internal material by accident.
    """
    tokens = _tokenize(query)
    if not tokens:
        return []

    fts_query = " OR ".join(f'"{token}"' for token in tokens)
    # The FTS table stores ``chunk_id`` (the chunk's id) but no category, so
    # join chunk -> document to enforce the exclusion in SQL. Filtering
    # before LIMIT keeps ``limit`` meaning "at most this many returned hits".
    sql = """
        SELECT knowledge_chunk_fts.chunk_id, knowledge_chunk_fts.title,
               knowledge_chunk_fts.heading,
               snippet(knowledge_chunk_fts, 3, '[', ']', '…', 18) AS snippet,
               bm25(knowledge_chunk_fts) AS rank
        FROM knowledge_chunk_fts
        JOIN knowledge_chunk AS chunk
          ON chunk.id = knowledge_chunk_fts.chunk_id
        JOIN knowledge_document AS document
          ON document.id = chunk.document_id
        WHERE knowledge_chunk_fts MATCH %s
          AND (%s OR TRIM(LOWER(COALESCE(document.category, ''))) <> %s)
        ORDER BY rank
        LIMIT %s
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                sql,
                [fts_query, int(include_internal), INTERNAL_CATEGORY, limit],
            )
            rows = cursor.fetchall()
    except DatabaseError:
        return _fallback_search(tokens, limit, include_internal=include_internal)
    return [SearchHit(int(row[0]), row[1], row[2], row[3], float(row[4])) for row in rows]


def _tokenize(query: str) -> list[str]:
    """Extract at most twelve distinct, meaningful alphanumeric tokens."""
    tokens = (token for token in _TOKEN.findall(query.lower()) if len(token) >= 2)
    return list(dict.fromkeys(token for token in tokens if token not in STOPWORDS))[:12]


def _fallback_search(
    tokens: list[str], limit: int, *, include_internal: bool = False
) -> list[SearchHit]:
    """Search chunk text directly when FTS5 is unavailable.

    Applies the same Internal-category exclusion as ``search`` -- before the
    ``[:limit]`` slice, so limit semantics match the FTS path -- unless
    ``include_internal`` is explicitly set.
    """
    if not tokens or limit <= 0:
        return []

    condition = Q()
    for token in tokens[:3]:
        condition |= Q(content__icontains=token) | Q(heading__icontains=token)
    if not include_internal:
        condition &= ~Q(document__category__iexact=INTERNAL_CATEGORY)

    chunks = (
        Chunk.objects.filter(condition)
        .select_related("document")
        .order_by("document", "ordinal")[:limit]
    )
    return [
        SearchHit(
            chunk_id=chunk.id,
            title=chunk.document.title,
            heading=chunk.heading,
            snippet=chunk.content[:240],
            rank=0.0,
        )
        for chunk in chunks
    ]


def format_hits(hits: list[SearchHit]) -> str:
    """Render retrieved excerpts as the plain-text block shown to agents."""
    if not hits:
        return "No matching policy excerpts were found."

    blocks = []
    for number, hit in enumerate(hits, start=1):
        label = f"[{number}] {hit.title}"
        if hit.heading:
            label += f" — {hit.heading}"
        blocks.append(f"{label}\n{hit.snippet}")
    return "\n\n".join(blocks)
