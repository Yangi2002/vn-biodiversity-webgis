"""Conservative whole-name matching for serving, not fuzzy document retrieval."""

import re
import unicodedata


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def mentions(question: str, name: str | None) -> bool:
    if not name or len(name.strip()) < 3:
        return False
    return re.search(r"(?<!\w)" + re.escape(normalize(name)) + r"(?!\w)", normalize(question)) is not None


def resolve_entities(question: str, rows) -> list[str]:
    matches = []
    for entity_id, metadata in rows:
        lengths = [len(normalize(name)) for name in (
            metadata.get("vietnamese_name"), metadata.get("scientific_name")
        ) if mentions(question, name)]
        if lengths:
            matches.append((max(lengths), entity_id))
    if not matches:
        return []
    longest = max(length for length, _ in matches)
    return sorted({entity for length, entity in matches if length == longest})
