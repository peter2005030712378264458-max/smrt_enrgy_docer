"""Only the registry selects drivers. Profiles contain aliases, never credentials."""
from typing import Protocol

from .postgres import PostgreSQL


class Source(Protocol):
    kind: str

    def probe(self) -> None: ...
    def objects(self) -> list[dict]: ...
    def inspect(self, name: str) -> dict: ...


def provider(entry) -> Source:
    if isinstance(entry, str):
        return PostgreSQL(entry)
    if isinstance(entry, dict) and entry.get('kind') == 'mongodb':
        from .mongo import MongoDB
        return MongoDB(entry)
    raise ValueError('Неизвестный тип источника')
