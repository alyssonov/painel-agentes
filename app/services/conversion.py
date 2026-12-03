"""Conversão: visitas → vendas de cada anúncio e de cada marketplace, e quanto vem da publicidade.

Só leitura do banco. Visitas = diferença entre as fotos diárias do contador (app/sync/item_views.py):
com menos de 30 dias de fotos, o período é "desde a primeira foto". Vendas = pedidos do Olist
ligados ao anúncio pelo SKU. Publicidade: Mercado Ads por anúncio (vendas atribuídas pelo Mercado
Livre); Shopee Ads só para a loja toda (a Shopee não informa por anúncio nesta API).
"""

import random
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import local_day_bounds_utc, local_today
from app.models import AdDaily, AdGroup, ItemViews, Listing, Order, OrderItem
from app.models.enums import CHANNEL_LABELS, Channel, KanbanStatus

DAYS = 30
MIN_VIEWS = 50  # visitas para julgar um anúncio


@dataclass
class ItemConversion:
    channel: str
    item_id: str
    title: str
    views: int
    orders: int = 0
    units: int = 0
    ads_units: int | None = None  # Mercado Ads: unidades vendidas pela publicidade
    low: bool = False  # muita visita, pouca venda

    @property
    def conversion(self) -> float | None:
        return self.orders / self.views * 100 if self.views else None

    @property
    def paid_pct(self) -> float | None:
        if self.ads_units is None or not self.units:
            return None
        return min(100.0, self.ads_units / self.units * 100)


@dataclass
class ChannelConversion:
    channel: str
    since: date | None  # primeiro dia contado (None = ainda sem visitas suficientes)
    views: int = 0
    orders: int = 0  # pedidos dos anúncios com visitas
    all_orders: int = 0  # todos os pedidos do marketplace no período
    ads_sales: int = 0

    @property
    def label(self) -> str:
        return CHANNEL_LABELS[Channel(self.channel)]

    @property
    def conversion(self) -> float | None:
        return self.orders / self.views * 100 if self.views else None

    @property
    def paid_pct(self) -> float | None:
        return min(100.0, self.ads_sales / self.all_orders * 100) if self.all_orders else None

    @property
    def partial(self) -> bool:
        return self.since is not None and self.since > local_today() - timedelta(days=DAYS)


@dataclass
class ConversionView:
    channels: list[ChannelConversion]
    items: list[ItemConversion] = field(default_factory=list)


def _period_views(db: Session, channel: str, today: date) -> tuple[dict[str, int], date | None]:
    """Visitas de cada anúncio no período e o primeiro dia contado.

    Para cada anúncio: foto mais recente − foto base (a mais recente até 30 dias atrás; sem ela,
    a primeira foto). Anúncio com uma foto só ainda não entra.
    """
    start = today - timedelta(days=DAYS)
    base_day = dict(db.execute(select(ItemViews.item_id, func.max(ItemViews.day)).where(
        ItemViews.channel == channel, ItemViews.day <= start).group_by(ItemViews.item_id)).all())
    recent: dict[str, list[tuple[date, int]]] = {}
    for item_id, day, views in db.execute(select(ItemViews.item_id, ItemViews.day, ItemViews.views).where(
            ItemViews.channel == channel, ItemViews.day > start).order_by(ItemViews.day)).all():
        recent.setdefault(item_id, []).append((day, views))
    base_views = {}
    if base_day:
        for item_id, day, views in db.execute(select(ItemViews.item_id, ItemViews.day, ItemViews.views).where(
                ItemViews.channel == channel, ItemViews.item_id.in_(list(base_day)),
                ItemViews.day <= start)).all():
            if base_day.get(item_id) == day:
                base_views[item_id] = (day, views)
    result, since = {}, None
    for item_id, rows in recent.items():
        last_day, last = rows[-1]
        base = base_views.get(item_id) or (rows[0] if len(rows) > 1 else None)
        if base is None or base[0] >= last_day:
            continue
        result[item_id] = max(0, last - base[1])
        since = base[0] if since is None else min(since, base[0])
    return result, since


def _demo_view(db: Session, channel: str, today: date) -> ConversionView:
    """Loja fictícia: visitas inventadas (fixas no dia) a partir dos pedidos fictícios do período."""
    start_day = today - timedelta(days=DAYS)
    start_utc = local_day_bounds_utc(start_day + timedelta(days=1))[0]
    rng = random.Random(today.toordinal())
    channels, items = [], []
    for ch in (Channel.ML, Channel.SHOPEE):
        if channel and channel != ch:
            continue
        summary = ChannelConversion(ch, start_day)
        sold: dict[str, list] = {}
        for sku, name, order_id, qty in db.execute(
                select(OrderItem.sku, OrderItem.title, OrderItem.order_id, OrderItem.quantity)
                .join(Order, Order.id == OrderItem.order_id)
                .where(Order.channel == ch, Order.is_demo.is_(True), Order.ordered_at >= start_utc,
                       Order.kanban_status != KanbanStatus.CANCELLED).order_by(OrderItem.sku)).all():
            entry = sold.setdefault(sku or "", [name or sku, set(), 0])
            entry[1].add(order_id)
            entry[2] += qty
        summary.all_orders = len({o for _, orders, _ in sold.values() for o in orders})
        summary.ads_sales = round(summary.all_orders * (0.32 if ch == Channel.ML else 0.18))
        for n, (sku, (title, orders, units)) in enumerate(sorted(sold.items())):
            per_sale = 260 if n % 7 == 3 else rng.randint(35, 90)  # alguns com muita visita e pouca venda
            views = len(orders) * per_sale + rng.randint(0, 40)
            ads = round(units * rng.uniform(0.1, 0.6)) if ch == Channel.ML else None
            items.append(ItemConversion(ch, f"DEMO-{sku}", title, views, len(orders), units, ads))
            summary.views += views
            summary.orders += len(orders)
        channels.append(summary)
    _flag_low(channels, items)
    items.sort(key=lambda i: (-i.views))
    return ConversionView(channels, items)


def _flag_low(channels: list[ChannelConversion], items: list[ItemConversion]) -> None:
    for c in channels:
        avg = c.conversion
        for it in items:
            if it.channel == c.channel and avg is not None and it.views >= MIN_VIEWS:
                it.low = (it.conversion or 0) < avg / 2


def conversion_view(db: Session, *, channel: str = "", demo: bool = False) -> ConversionView:
    today = local_today()
    if demo:
        return _demo_view(db, channel, today)
    channels, items = [], []
    for ch in (Channel.ML, Channel.SHOPEE):
        if channel and channel != ch:
            continue
        views, since = _period_views(db, ch, today)
        start_day = since or (today - timedelta(days=DAYS))
        start_utc = local_day_bounds_utc(start_day + timedelta(days=1))[0] if since else \
            local_day_bounds_utc(start_day)[0]
        summary = ChannelConversion(ch, since)
        summary.all_orders = int(db.scalar(select(func.count()).select_from(Order).where(
            Order.channel == ch, Order.is_demo.is_(demo), Order.ordered_at >= start_utc,
            Order.kanban_status != KanbanStatus.CANCELLED)) or 0)
        summary.ads_sales = int(db.scalar(select(func.coalesce(func.sum(AdDaily.sales), 0)).where(
            AdDaily.channel == ch, AdDaily.day > start_day, AdDaily.day <= today)) or 0)
        channels.append(summary)
        if not views:
            continue
        listings: dict[str, list[Listing]] = {}
        for row in db.scalars(select(Listing).where(Listing.channel == ch, Listing.item_id.in_(list(views)))):
            listings.setdefault(row.item_id, []).append(row)
        sku_item = {(r.sku or "").strip().lower(): item for item, rows in listings.items() for r in rows if r.sku}
        sold: dict[str, list[int]] = {}
        for sku, order_id, qty in db.execute(
                select(OrderItem.sku, OrderItem.order_id, OrderItem.quantity).join(Order, Order.id == OrderItem.order_id)
                .where(Order.channel == ch, Order.is_demo.is_(demo), Order.ordered_at >= start_utc,
                       Order.kanban_status != KanbanStatus.CANCELLED)).all():
            item = sku_item.get((sku or "").strip().lower())
            if item:
                entry = sold.setdefault(item, [set(), 0])
                entry[0].add(order_id)
                entry[1] += qty
        ads = {g.external_id: g.units for g in db.scalars(select(AdGroup).where(AdGroup.external_id.in_(list(views))))} \
            if ch == Channel.ML else {}
        for item_id, n in views.items():
            rows = listings.get(item_id) or []
            title = rows[0].title if rows else item_id
            orders, units = (len(sold[item_id][0]), sold[item_id][1]) if item_id in sold else (0, 0)
            items.append(ItemConversion(ch, item_id, title, n, orders, units, ads.get(item_id) if ch == Channel.ML else None))
            summary.views += n
            summary.orders += orders
    _flag_low(channels, items)
    items.sort(key=lambda i: (-i.views))
    return ConversionView(channels, items)
