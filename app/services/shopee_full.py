"""Estoque no Full da Shopee: quanto tem no armazém da Shopee e quando acaba. Só leitura.

Os números vêm do stock_info_v2 dos anúncios (app/sync/shopee_listings.py, a cada 6 h):
shopee_stock = armazém da Shopee; seller_stock = com a loja; total_reserved_stock = reservado
para promoção. O painel nunca mexe no estoque: mandar mais unidades continua na Shopee.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.alerts import AlertSpec
from app.core.db import utcnow
from app.core.text import plural
from app.models import Listing, Order, OrderItem
from app.models.enums import AlertSeverity, Channel, KanbanStatus
from app.services.full_stock import MAX_ALERTS, SALES_DAYS, SEND_MORE_DAYS, idle_days, is_parked, last_sales, send_days


@dataclass
class ShopeeFullRow:
    listing: Listing
    avg_daily: float
    send_days: int = SEND_MORE_DAYS
    last_sale: datetime | None = None

    @property
    def idle_days(self) -> int | None:
        return idle_days(self.last_sale)

    @property
    def full(self) -> int:
        return self.listing.full_quantity or 0

    @property
    def days_left(self) -> float | None:
        return self.full / self.avg_daily if self.avg_daily > 0 else None

    @property
    def situation(self) -> tuple[str, str]:
        """Mesmas regras do Full do Mercado Livre (texto + cor do selo)."""
        if self.full <= 0:
            return ("Acabou no Full", "erro") if self.avg_daily > 0 else ("Sem estoque no Full", "pausado")
        if self.avg_daily <= 0:
            return "Sem venda em 30 dias", "info"
        if self.days_left is not None and self.days_left < self.send_days:
            return "Mandar mais", "atencao"
        return "Em dia", "ok"


@dataclass
class ShopeeFullView:
    rows: list[ShopeeFullRow]
    checked_at: datetime | None
    full: int
    seller: int
    reserved: int

    @property
    def parked(self) -> list[ShopeeFullRow]:
        """Parados no Full da Shopee: unidades lá e sem venda há 60 dias ou mais."""
        rows = [r for r in self.rows if is_parked(r.full, r.last_sale)]
        return sorted(rows, key=lambda r: (r.idle_days is not None, -(r.idle_days or 0)))


def _sales(db: Session, demo: bool) -> tuple[dict[int, float], dict[str, float]]:
    """Média de vendas por dia na Shopee nos últimos SALES_DAYS dias, por produto e por SKU."""
    since = utcnow() - timedelta(days=SALES_DAYS)
    where = (Order.channel == Channel.SHOPEE, Order.is_demo.is_(demo), Order.ordered_at >= since,
             Order.kanban_status != KanbanStatus.CANCELLED)
    by_product = {pid: float(n or 0) / SALES_DAYS for pid, n in db.execute(
        select(OrderItem.product_id, func.sum(OrderItem.quantity)).join(Order)
        .where(*where, OrderItem.product_id.is_not(None)).group_by(OrderItem.product_id)).all()}
    by_sku = {str(sku).lower(): float(n or 0) / SALES_DAYS for sku, n in db.execute(
        select(OrderItem.sku, func.sum(OrderItem.quantity)).join(Order)
        .where(*where, OrderItem.sku.is_not(None)).group_by(OrderItem.sku)).all()}
    return by_product, by_sku


def shopee_full_view(db: Session, *, demo: bool = False) -> ShopeeFullView:
    by_product, by_sku = _sales(db, demo)
    listings = db.scalars(select(Listing).where(
        Listing.channel == Channel.SHOPEE, Listing.status != "closed",
        or_(Listing.fulfillment.is_(True), Listing.full_quantity > 0)))
    last_product, last_sku, _ = last_sales(db, Channel.SHOPEE, demo)
    rows, days = [], send_days(db, "shopee")
    for li in listings:
        avg = by_product.get(li.product_id) if li.product_id else None
        if avg is None:
            avg = by_sku.get((li.sku or "").lower(), 0.0)
        when = last_product.get(li.product_id) if li.product_id else None
        when = when or last_sku.get((li.sku or "").strip().lower())
        rows.append(ShopeeFullRow(li, avg, days, when))
    rank = {"erro": 0, "atencao": 1, "info": 2, "ok": 3, "pausado": 4}
    rows.sort(key=lambda r: (rank.get(r.situation[1], 5), r.days_left if r.days_left is not None else 1e9))
    checked = max((r.listing.synced_at for r in rows if r.listing.synced_at), default=None)
    return ShopeeFullView(rows, checked, sum(r.full for r in rows),
                          sum(r.listing.seller_quantity or 0 for r in rows),
                          sum(r.listing.reserved_quantity or 0 for r in rows))


def shopee_full_alerts(db: Session) -> list[AlertSpec]:
    """Acabou no Full da Shopee (urgente) e acabando (mandar mais), os primeiros MAX_ALERTS + resumo."""
    specs = []
    for row in shopee_full_view(db).rows:
        label, tone = row.situation
        name = row.listing.title + (f" ({row.listing.variation_label})" if row.listing.variation_label else "")
        if tone == "erro":
            specs.append(AlertSpec(f"acabou:{row.listing.external_id}", AlertSeverity.CRITICAL,
                                   f"Acabou no Full da Shopee: {name}",
                                   f"Vendia cerca de {row.avg_daily:.1f} por dia. Mande mais unidades ao armazém da Shopee.".replace(".", ",", 1),
                                   "pagina"))
        elif tone == "atencao":
            specs.append(AlertSpec(f"acabando:{row.listing.external_id}", AlertSeverity.WARNING,
                                   f"Mandar mais para o Full da Shopee: {name}",
                                   f"Restam {row.full} no Full da Shopee, para cerca de {plural(round(row.days_left), 'dia')}.",
                                   "pagina"))
    if len(specs) > MAX_ALERTS:
        rest = len(specs) - MAX_ALERTS
        specs = specs[:MAX_ALERTS] + [AlertSpec("resumo", AlertSeverity.INFO, f"Mais {plural(rest, 'aviso')} do Full da Shopee",
                                                "Veja em Estoque → No Full (Shopee).", "pagina")]
    return specs
