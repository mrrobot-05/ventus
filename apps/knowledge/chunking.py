"""Pure helpers for turning authored Markdown into bounded text chunks."""

from __future__ import annotations

import re
from dataclasses import dataclass

_H1 = re.compile(r"^#\s+(.+)$")
_H2 = re.compile(r"^##\s+(.+)$")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_PARAGRAPH = re.compile(r"\n\s*\n")


@dataclass(frozen=True)
class ChunkData:
    """A single chunk before it is attached to a Document."""

    heading: str
    content: str


def parse_document(text: str) -> tuple[dict[str, str], str]:
    """Split optional ``---`` front matter from a document body.

    Front matter is a small set of ``key: value`` pairs; a full YAML parser is
    intentionally avoided. Values and the returned body are whitespace-stripped.
    """
    lines = text.strip().splitlines()
    metadata: dict[str, str] = {}

    if lines and lines[0].strip() == "---":
        closing = next(
            (index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---"),
            None,
        )
        if closing is not None:
            for line in lines[1:closing]:
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip()
                if key:
                    metadata[key] = value.strip()
            lines = lines[closing + 1 :]

    return metadata, "\n".join(lines).strip()


def chunk_markdown(body: str, max_chars: int = 1200) -> list[ChunkData]:
    """Split a Markdown body into chunks, keeping section headings attached."""
    lines = body.strip().splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and _H1.match(lines[0].strip()):
        lines = lines[1:]

    sections: list[tuple[str, list[str]]] = []
    heading = "Overview"
    current: list[str] = []
    for line in lines:
        match = _H2.match(line.strip())
        if match:
            if any(part.strip() for part in current):
                sections.append((heading, current))
            heading = match.group(1).strip()
            current = []
        else:
            current.append(line)
    if any(part.strip() for part in current):
        sections.append((heading, current))

    chunks: list[ChunkData] = []
    for section_heading, section_lines in sections:
        text = "\n".join(section_lines).strip()
        if not text:
            continue
        pieces = [text] if len(text) <= max_chars else _split_long_text(text, max_chars)
        chunks.extend(ChunkData(section_heading, piece) for piece in pieces if piece.strip())
    return chunks


def slugify_filename(stem: str) -> str:
    """Turn a filename stem into a lowercase, hyphenated slug."""
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")


def _split_long_text(text: str, max_chars: int) -> list[str]:
    """Pack blank-line paragraphs, splitting oversized ones further."""
    paragraphs = [part.strip() for part in _PARAGRAPH.split(text)]
    pieces: list[str] = []
    current = ""

    for paragraph in paragraphs:
        if not paragraph:
            continue
        if len(paragraph) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            pieces.extend(_split_paragraph(paragraph, max_chars))
            continue
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                pieces.append(current)
            current = paragraph

    if current:
        pieces.append(current)
    return pieces


def _split_paragraph(paragraph: str, max_chars: int) -> list[str]:
    """Pack sentences, falling back to words for a single long sentence."""
    sentences = [part.strip() for part in _SENTENCE.split(paragraph)]
    pieces: list[str] = []
    current = ""

    for sentence in sentences:
        if not sentence:
            continue
        if len(sentence) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            pieces.extend(_split_words(sentence, max_chars))
            continue
        candidate = f"{current} {sentence}" if current else sentence
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                pieces.append(current)
            current = sentence

    if current:
        pieces.append(current)
    return pieces


def _split_words(text: str, max_chars: int) -> list[str]:
    """Pack words, hard-slicing any single word longer than the cap."""
    pieces: list[str] = []
    current = ""

    for word in text.split():
        if len(word) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            pieces.extend(
                word[start : start + max_chars] for start in range(0, len(word), max_chars)
            )
            continue
        candidate = f"{current} {word}" if current else word
        if len(candidate) <= max_chars:
            current = candidate
        else:
            pieces.append(current)
            current = word

    if current:
        pieces.append(current)
    return pieces
