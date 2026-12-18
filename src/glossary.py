"""Business glossary (glossary/glossary.yaml): what a term means and the SQL that computes it."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, TypeAdapter


class GlossaryEntry(BaseModel):
    term: str
    aliases: list[str] = Field(default_factory=list)
    definition: str
    sql: str
    tables: list[str]


_ENTRIES = TypeAdapter(list[GlossaryEntry])


def normalize_term(text: str) -> str:
    """Case-, accent- and whitespace-insensitive key: "Ticket  Médio" -> "ticket medio"."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.split())


class Glossary:
    def __init__(self, entries: list[GlossaryEntry]) -> None:
        self.entries = entries
        self._index: dict[str, GlossaryEntry] = {}
        for entry in entries:
            for key in (entry.term, *entry.aliases):
                normalized = normalize_term(key)
                if self._index.get(normalized, entry) is not entry:
                    raise ValueError(f"Glossary term or alias {key!r} is defined twice")
                self._index[normalized] = entry

    @classmethod
    def load(cls, path: Path) -> Glossary:
        return cls(_ENTRIES.validate_python(yaml.safe_load(path.read_text(encoding="utf-8"))))

    def lookup(self, term: str) -> GlossaryEntry | None:
        return self._index.get(normalize_term(term))

    def terms(self) -> list[str]:
        return [entry.term for entry in self.entries]
