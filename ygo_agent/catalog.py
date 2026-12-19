"""读取用户选择的 YGOPro 正式卡库。"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3


@dataclass(frozen=True)
class Card:
    name: str
    description: str
    attack: int
    defense_raw: int
    level: int
    type_raw: int


class CardCatalog:
    def __init__(self, root: Path):
        file = (Path(root) / "cards.cdb").resolve()
        if not file.is_file():
            raise FileNotFoundError("所选目录缺少 cards.cdb")
        self.uri = file.as_uri() + "?mode=ro"

    def get(self, card_id: int) -> Card | None:
        with closing(sqlite3.connect(self.uri, uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            row = db.execute(
                "SELECT t.name, t.desc, d.atk, d.def, d.level, d.type "
                "FROM datas d JOIN texts t ON t.id=d.id WHERE d.id=?", (card_id,)
            ).fetchone()
        if row is None:
            return None
        name, description, attack, defense, level, type_raw = row
        return Card(name or "", description or "", int(attack), int(defense),
                    int(level) & 0xff, int(type_raw))
