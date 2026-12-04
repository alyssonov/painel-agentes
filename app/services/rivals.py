"""Anúncios que disputam entre si (dica 7 do dono, 04/12/2026). Só leitura.

O mesmo produto do Olist em dois ou mais anúncios abertos do Mercado Livre: eles dividem as
visitas e a busca. Mostra as visitas de cada anúncio nos últimos 30 dias (fotos diárias do
contador, app/services/conversion.py) e as vendas do produto no Mercado Livre no mesmo período.
As vendas por anúncio não aparecem: os pedidos vêm do Olist, que não diz de qual anúncio saiu a
venda. O painel não pausa nem junta anúncios; isso continua no Mercado Livre.
"""

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.timeutil import local_today
from app.models import Listing, Order, OrderItem, Product
from app.models.enums import Channel, KanbanStatus
from app.services.conversion import DAYS, _period_views


@dataclass
class RivalListing:
    item_id: str
    title: str
    price_cents: int
    status: str
    full: bool
    catalog: bool
    permalink: str | None
    views: int | None  # None = ainda sem 2 fotos do contador


@dataclass
class RivalGroup:
    product: Product
    listings: list[RivalListing]
    units: int    # vendidas no Mercado Livre em DAYS dias (todos os anúncios juntos)
    orders: int

    @property
    def views(self) -> int:
        return sum(li.views or 0 for li in self.listings)

    @property
    def leader(self) -> RivalListing | None:
        """O anúncio com mais visitas (quando há visitas)."""
        best = max(self.listings, key=lambda li: li.views or 0)
        return best if best.views else None

    @property
    def tip(self) -> str:
        n = len(self.listings)
        if self.leader is None:
            return f"{n} anúncios do mesmo produto dividem a busca. Concentre num anúncio só."
        share = round(self.leader.views / self.views * 100) if self.views else 0
        return (f"O anúncio {self.leader.item_id} leva {share}% das visitas. Concentre nele (preço, fotos, "
                "publicidade) e pause ou junte os outros no Mercado Livre.")


def rival_groups(db: Session, *, demo: bool = False) -> list[RivalGroup]:
    by_product: dict[int, dict[str, Listing]] = {}
    for li in db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.status != "closed",
                                               Listing.product_id.is_not(None)).order_by(Listing.item_id)):
        by_product.setdefault(li.product_id, {}).setdefault(li.item_id, li)  # variações: 1 por anúncio
    groups = {pid: items for pid, items in by_product.items() if len(items) >= 2}
    if not groups:
        return []
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(list(groups))))}
    views, _ = _period_views(db, Channel.ML, local_today())
    since = utcnow() - timedelta(days=DAYS)
    sold = {pid: (int(u or 0), int(o or 0)) for pid, u, o in db.execute(
        select(OrderItem.product_id, func.sum(OrderItem.quantity), func.count(func.distinct(OrderItem.order_id)))
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.channel == Channel.ML, Order.is_demo.is_(demo), Order.ordered_at >= since,
               Order.kanban_status != KanbanStatus.CANCELLED, OrderItem.product_id.in_(list(groups)))
        .group_by(OrderItem.product_id)).all()}
    result = []
    for pid, items in groups.items():
        if pid not in products:
            continue
        rows = [RivalListing(li.item_id, li.title, li.price_cents, li.status, li.fulfillment, li.catalog_listing,
                             li.permalink, views.get(li.item_id)) for li in items.values()]
        rows.sort(key=lambda r: -(r.views or 0))
        units, orders = sold.get(pid, (0, 0))
        result.append(RivalGroup(products[pid], rows, units, orders))
    result.sort(key=lambda g: (-g.views, -g.units, g.product.name))
    return result
