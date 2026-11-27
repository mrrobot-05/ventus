"""Create a standalone FTS5 index for knowledge chunks and keep it in sync.

The index is a plain FTS5 virtual table rather than an ``external content``
table, so its shadow tables hold their own copy of the indexed text. SQLite
triggers on ``knowledge_chunk`` insert, delete and refresh the matching FTS
row whenever a chunk changes. This keeps retrieval independent of Django's
ORM write paths (including ``bulk_create``) while remaining reversible.
"""

from django.db import migrations

CREATE_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_chunk_fts USING fts5(
    chunk_id UNINDEXED,
    title,
    heading,
    content,
    tokenize = 'porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS knowledge_chunk_ai AFTER INSERT ON knowledge_chunk BEGIN
    INSERT INTO knowledge_chunk_fts(rowid, chunk_id, title, heading, content)
    VALUES (new.id, new.id,
            COALESCE((SELECT title FROM knowledge_document WHERE id = new.document_id), ''),
            new.heading, new.content);
END;
CREATE TRIGGER IF NOT EXISTS knowledge_chunk_ad AFTER DELETE ON knowledge_chunk BEGIN
    DELETE FROM knowledge_chunk_fts WHERE rowid = old.id;
END;
CREATE TRIGGER IF NOT EXISTS knowledge_chunk_au AFTER UPDATE ON knowledge_chunk BEGIN
    DELETE FROM knowledge_chunk_fts WHERE rowid = old.id;
    INSERT INTO knowledge_chunk_fts(rowid, chunk_id, title, heading, content)
    VALUES (new.id, new.id,
            COALESCE((SELECT title FROM knowledge_document WHERE id = new.document_id), ''),
            new.heading, new.content);
END;
"""

DROP_FTS = """
DROP TRIGGER IF EXISTS knowledge_chunk_ai;
DROP TRIGGER IF EXISTS knowledge_chunk_ad;
DROP TRIGGER IF EXISTS knowledge_chunk_au;
DROP TABLE IF EXISTS knowledge_chunk_fts;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("knowledge", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(sql=CREATE_FTS, reverse_sql=DROP_FTS),
    ]
