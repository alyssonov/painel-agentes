"""Calendário de datas fortes de venda, com o que vendeu na mesma época do ano passado.

Datas do varejo brasileiro e as campanhas dos marketplaces (9.9, 10.10, 11.11, 12.12 na
Shopee; Black Friday em todos), mais datas da moto. O painel avisa algumas semanas antes
(``LEAD_DAYS``) para dar tempo de comprar, mostrando os produtos que mais venderam nas
mesmas datas do ano anterior e se o estoque de hoje cobre aquele volume. Só leitura.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_day_bounds_utc
from app.models import Order, OrderItem, Product, StockSnapshot
from app.models.enums import KanbanStatus

LEAD_DAYS = 21       # avisa 3 semanas antes
SHOW_DAYS = 75       # a tela mostra o que vem nos próximos 75 dias
WINDOW_BEFORE = 14   # "mesma época": 2 semanas antes da data...
WINDOW_AFTER = 3     # ...até 3 dias depois


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-ésimo dia da semana do mês (weekday: 0 = segunda … 6 = domingo)."""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _black_friday(year: int) -> date:
    return _nth_weekday(year, 11, 3, 4) + timedelta(days=1)  # dia seguinte à 4ª quinta de novembro


def dates_for(year: int) -> list[tuple[date, str, str]]:
    """(data, nome, por que importa) de um ano."""
    bf = _black_friday(year)
    return sorted([
        (date(year, 3, 15), "Dia do Consumidor", "Campanhas de desconto no Mercado Livre e na Shopee."),
        (_nth_weekday(year, 5, 6, 2), "Dia das Mães", "Presentes e acessórios."),
        (date(year, 6, 12), "Dia dos Namorados", "Presentes e acessórios."),
        (date(year, 7, 1), "Férias de julho", "Mais viagens de moto: manutenção, bagageiros, capas."),
        (date(year, 7, 27), "Dia do Motociclista", "Data da moto: ações e promoções do setor."),
        (_nth_weekday(year, 8, 6, 2), "Dia dos Pais", "Presente para quem anda de moto: forte para acessórios."),
        (date(year, 9, 9), "9.9 (Shopee)", "Campanha grande da Shopee."),
        (date(year, 9, 15), "Dia do Cliente", "Campanhas de desconto."),
        (date(year, 10, 1), "Começo da temporada de chuvas", "Capas de chuva, botas e proteção (Sudeste/Centro-Oeste)."),
        (date(year, 10, 10), "10.10 (Shopee)", "Campanha da Shopee."),
        (date(year, 11, 11), "11.11 (Shopee)", "Uma das maiores campanhas da Shopee."),
        (bf, "Black Friday", "A maior data do ano no Mercado Livre e na Shopee."),
        (bf + timedelta(days=3), "Cyber Monday", "Continuação da Black Friday."),
        (date(year, 12, 12), "12.12 (Shopee)", "Última grande campanha do ano na Shopee."),
        (date(year, 12, 25), "Natal", "Presentes: as vendas se concentram até uns 10 dias antes."),
    ])


@dataclass
class LastYearItem:
    name: str
    sku: str
    sold: int          # vendidos na mesma época do ano passado
    stock: int | None  # disponível hoje no Olist

    @property
    def short(self) -> bool:
        return self.stock is not None and self.stock < self.sold


@dataclass
class SalesDate:
    day: date
    name: str
    why: str
    days_until: int
    last_year: list[LastYearItem] = field(default_factory=list)
    history: bool = False  # havia vendas na mesma época do ano passado

    @property
    def soon(self) -> bool:
        return self.days_until <= LEAD_DAYS


def _last_year(db: Session, day: date, limit: int) -> tuple[list[LastYearItem], bool]:
    ref = day.replace(year=day.year - 1) if not (day.month == 2 and day.day == 29) else day - timedelta(days=366)
    start, _ = local_day_bounds_utc(ref - timedelta(days=WINDOW_BEFORE))
    _, end = local_day_bounds_utc(ref + timedelta(days=WINDOW_AFTER))
    rows = db.execute(
        select(OrderItem.product_id, func.sum(OrderItem.quantity))
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.ordered_at >= start, Order.ordered_at < end, Order.is_demo.is_(False),
               Order.kanban_status != KanbanStatus.CANCELLED, OrderItem.product_id.is_not(None))
        .group_by(OrderItem.product_id).order_by(func.sum(OrderItem.quantity).desc()).limit(limit)).all()
    if not rows:
        return [], False
    ids = [pid for pid, _ in rows]
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(ids)))}
    latest = select(func.max(StockSnapshot.id)).where(StockSnapshot.product_id.in_(ids)).group_by(StockSnapshot.product_id)
    stock = {s.product_id: s for s in db.scalars(select(StockSnapshot).where(StockSnapshot.id.in_(latest)))}
    items = []
    for pid, qty in rows:
        p, snap = products.get(pid), stock.get(pid)
        available = (snap.quantity - (snap.reserved or 0)) if snap is not None else None
        items.append(LastYearItem(p.name if p else "Produto", p.sku if p else "", int(qty or 0), available))
    return items, True


def upcoming(db: Session, today: date, *, days: int = SHOW_DAYS, top: int = 8) -> list[SalesDate]:
    out = []
    for year in (today.year, today.year + 1):
        for day, name, why in dates_for(year):
            until = (day - today).days
            if 0 <= until <= days:
                items, history = _last_year(db, day, top)
                out.append(SalesDate(day, name, why, until, items, history))
    return out
