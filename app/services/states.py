"""Vendas por estado: faturamento e pedidos por UF de entrega, para o mapa e o ranking. Só leitura.

O estado vem do pedido no Olist (app/sync/olist_sync.py). Pedidos antigos ganham o estado aos
poucos (60 por leitura do Olist); enquanto isso aparecem como "ainda sem estado".
"""

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Order
from app.models.enums import KanbanStatus

NAMES = {
    "AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas", "BA": "Bahia", "CE": "Ceará",
    "DF": "Distrito Federal", "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão", "MT": "Mato Grosso",
    "MS": "Mato Grosso do Sul", "MG": "Minas Gerais", "PA": "Pará", "PB": "Paraíba", "PR": "Paraná",
    "PE": "Pernambuco", "PI": "Piauí", "RJ": "Rio de Janeiro", "RN": "Rio Grande do Norte",
    "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima", "SC": "Santa Catarina", "SP": "São Paulo",
    "SE": "Sergipe", "TO": "Tocantins",
}
# Mapa em blocos: cada estado é um quadrado na posição (coluna, linha) aproximada do mapa real.
TILES = {
    "RR": (1, 0), "AP": (3, 0),
    "AM": (1, 1), "PA": (2, 1), "MA": (3, 1), "CE": (4, 1), "RN": (5, 1),
    "AC": (0, 2), "RO": (1, 2), "TO": (2, 2), "PI": (3, 2), "PE": (4, 2), "PB": (5, 2),
    "MT": (1, 3), "GO": (2, 3), "BA": (3, 3), "AL": (4, 3), "SE": (5, 3),
    "MS": (1, 4), "DF": (2, 4), "MG": (3, 4), "ES": (4, 4),
    "SP": (2, 5), "RJ": (3, 5),
    "PR": (2, 6), "SC": (2, 7), "RS": (2, 8),
}
REGIONS = {
    "Norte": {"AC", "AP", "AM", "PA", "RO", "RR", "TO"}, "Nordeste": {"AL", "BA", "CE", "MA", "PB", "PE", "PI", "RN", "SE"},
    "Centro-Oeste": {"DF", "GO", "MT", "MS"}, "Sudeste": {"ES", "MG", "RJ", "SP"}, "Sul": {"PR", "RS", "SC"},
}
LEVELS = 5


@dataclass
class StateRow:
    uf: str
    revenue: int = 0
    orders: int = 0
    share: float = 0.0
    level: int = 0  # 0 = sem vendas; 1..5 = intensidade da cor no mapa

    @property
    def name(self) -> str:
        return NAMES[self.uf]

    @property
    def ticket(self) -> int:
        return self.revenue // self.orders if self.orders else 0


@dataclass
class StatesView:
    rows: list[StateRow]  # ordenados pelo critério escolhido (maior primeiro)
    tiles: list[tuple[StateRow, int, int]]  # (estado, coluna, linha) para o mapa
    total_revenue: int
    total_orders: int
    unknown_orders: int  # pedidos ainda sem estado
    unknown_revenue: int
    regions: list[tuple[str, int, int, float]] = field(default_factory=list)  # (região, faturamento, pedidos, %)

    @property
    def coverage(self) -> float:
        known = self.total_orders - self.unknown_orders
        return known / self.total_orders * 100 if self.total_orders else 0.0


def states_view(db: Session, start: datetime, end: datetime, *, by: str = "faturamento",
                channel: str = "", demo: bool = False) -> StatesView:
    query = (select(Order.state_uf, func.count(), func.coalesce(func.sum(Order.items_total_cents), 0))
             .where(Order.ordered_at >= start, Order.ordered_at < end, Order.is_demo.is_(demo),
                    Order.kanban_status != KanbanStatus.CANCELLED)
             .group_by(Order.state_uf))
    if channel:
        query = query.where(Order.channel == channel)
    rows = {uf: StateRow(uf) for uf in NAMES}
    unknown_orders = unknown_revenue = 0
    for uf, orders, revenue in db.execute(query).all():
        if uf in rows:
            rows[uf].orders += int(orders)
            rows[uf].revenue += int(revenue)
        else:
            unknown_orders += int(orders)
            unknown_revenue += int(revenue)
    key = (lambda r: r.orders) if by == "pedidos" else (lambda r: r.revenue)
    known_total = sum(key(r) for r in rows.values())
    top = max((key(r) for r in rows.values()), default=0)
    for r in rows.values():
        r.share = key(r) / known_total * 100 if known_total else 0.0
        r.level = 0 if not key(r) else max(1, min(LEVELS, -(-key(r) * LEVELS // top)))
    ordered = sorted(rows.values(), key=lambda r: (-key(r), r.uf))
    regions = []
    for name, ufs in REGIONS.items():
        rev = sum(rows[u].revenue for u in ufs)
        n = sum(rows[u].orders for u in ufs)
        regions.append((name, rev, n, (rev if by != "pedidos" else n) / known_total * 100 if known_total else 0.0))
    regions.sort(key=lambda x: -x[3])
    return StatesView(
        rows=ordered, tiles=[(rows[uf], c, r) for uf, (c, r) in TILES.items()],
        total_revenue=sum(r.revenue for r in rows.values()) + unknown_revenue,
        total_orders=sum(r.orders for r in rows.values()) + unknown_orders,
        unknown_orders=unknown_orders, unknown_revenue=unknown_revenue, regions=regions)
