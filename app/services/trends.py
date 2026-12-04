"""Tendências do Mercado Livre: o que estão buscando e se a loja tem anúncio para isso. Só leitura.

Leitura semanal em app/sync/ml_catalog.py (GET /trends/MLB e /trends/MLB/{categoria}). A doc.
"Tendências" diz que, das 50 palavras, as 10 primeiras são as que mais crescem, as 20 seguintes
as mais buscadas e as 20 últimas as que mais ganharam popularidade (vs. 2 semanas atrás).
"""

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Listing
from app.models.enums import CHANNEL_LABELS
from app.services.search import matches, terms
from app.services.store_settings import get_setting
from app.sync.ml_catalog import TRENDS_SETTING
from app.core.text import plural

GROUPS = [(0, 10, "Crescendo mais"), (10, 30, "Mais buscadas"), (30, 50, "Ganhando popularidade")]

# Exemplo para a simulação (sem conta do ML conectada).
DEMO = {"general": ["kit relação cg 160", "capacete fechado", "pastilha de freio biz", "retrovisor fan 160",
                    "bateria moto 12v", "pneu traseiro 90/90-18", "óleo 10w30 moto", "farol de led moto",
                    "baú 45 litros", "manete de freio"],
        "categories": [{"id": "MLB1747", "listings": 12, "example": "Retrovisor CG 160 Par",
                        "keywords": ["retrovisor fan 160", "retrovisor titan", "retrovisor xre 300",
                                     "par de retrovisor bros", "retrovisor esportivo"]}]}


@dataclass
class TrendWord:
    keyword: str
    group: str
    listings: list[str] = field(default_factory=list)  # "Mercado Livre: Título"


@dataclass
class TrendBlock:
    title: str
    subtitle: str
    words: list[TrendWord]

    @property
    def missing(self) -> int:
        return sum(1 for w in self.words if not w.listings)


@dataclass
class TrendsView:
    blocks: list[TrendBlock]
    read_at: datetime | None
    demo: bool


def _group(index: int) -> str:
    return next((name for start, end, name in GROUPS if start <= index < end), "")


def trends_view(db: Session, *, demo: bool = False) -> TrendsView:
    data = DEMO if demo else (get_setting(db, TRENDS_SETTING) or {})
    listings = [li for li in db.scalars(select(Listing).where(Listing.status == "active"))]

    def words(keywords: list[str]) -> list[TrendWord]:
        out = []
        for i, kw in enumerate(keywords):
            wanted = terms(kw)
            found = []
            for li in listings:
                if wanted and matches(wanted, li.title):
                    label = f"{CHANNEL_LABELS.get(li.channel, li.channel)}: {li.title}"
                    if label not in found:
                        found.append(label)
                if len(found) >= 3:
                    break
            out.append(TrendWord(kw, _group(i), found))
        return out

    blocks = []
    for cat in data.get("categories") or []:
        blocks.append(TrendBlock(f"Na sua categoria: {cat.get('example')}",
                                 f"{plural(cat.get('listings'), 'anúncio seu')} nesta categoria ({cat.get('id')})",
                                 words(cat.get("keywords") or [])))
    if data.get("general"):
        blocks.append(TrendBlock("No Mercado Livre todo", "As buscas que mais crescem no site inteiro",
                                 words(data["general"])))
    read_at = datetime.fromisoformat(data["read_at"]) if data.get("read_at") else None
    return TrendsView(blocks, read_at, demo)
