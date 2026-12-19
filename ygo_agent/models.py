from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DeckList:
    id: str
    main: tuple[int, ...]
    extra: tuple[int, ...] = ()
    side: tuple[int, ...] = ()
