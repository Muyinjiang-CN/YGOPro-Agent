from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .models import DeckList


@dataclass(frozen=True)
class DeckParseIssue:
    line_number: int
    kind: str
    text: str


@dataclass
class ParsedDeck:
    deck: DeckList
    issues: list[DeckParseIssue] = field(default_factory=list)


def parse_ydk(path: str | Path) -> ParsedDeck:
    source = Path(path)
    zones: dict[str, list[int]] = {"main": [], "extra": [], "side": []}
    issues: list[DeckParseIssue] = []
    current: str | None = None
    markers = {"#main": "main", "#extra": "extra", "!side": "side"}
    with source.open("r", encoding="utf-8-sig", errors="replace") as handle:
        for number, raw in enumerate(handle, 1):
            line = raw.strip()
            if not line:
                continue
            if line in markers:
                current = markers[line]
                continue
            if line.startswith("#"):
                continue
            if current is None:
                issues.append(DeckParseIssue(number, "card_before_section", line))
                continue
            try:
                zones[current].append(int(line))
            except ValueError:
                issues.append(DeckParseIssue(number, "non_integer_card_id", line))
    return ParsedDeck(DeckList(source.stem, tuple(zones["main"]), tuple(zones["extra"]), tuple(zones["side"])), issues)
