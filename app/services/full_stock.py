"""Estoque no Full (Mercado Livre): quanto tem lá, quanto está preso e quando acaba. Só leitura.

Leitura em app/sync/ml_catalog.py (GET /inventories/{id}/stock/fulfillment). O painel nunca mexe
no estoque: mandar mais unidades ou retirar continua no Mercado Livre.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.alerts import AlertSpec
from app.core.db import utcnow
from app.models import FullStock, Listing, Order, OrderItem
from app.models.enums import AlertSeverity, Channel, KanbanStatus
from app.core.text import plural

SALES_DAYS = 30
PARKED_DAYS = 60  # unidades no Full sem venda há mais que isso = paradas (o Full cobra armazenagem)
SEND_MORE_DAYS = 20  # menos que isso de estoque no Full = hora de mandar mais (o envio leva dias)
MAX_ALERTS = 6
# Dias configuráveis em cada aba do Full (store_settings); sem configuração, SEND_MORE_DAYS.
SEND_DAYS_KEYS = {"ml": "full_send_days_ml", "shopee": "full_send_days_shopee"}


def send_days(db: Session, channel: str) -> int:
    """Abaixo de quantos dias de estoque no Full o painel pede para mandar mais (1 a 90)."""
    from app.services.store_settings import get_setting

    try:
        value = int(get_setting(db, SEND_DAYS_KEYS[channel]) or SEND_MORE_DAYS)
    except (TypeError, ValueError):
        return SEND_MORE_DAYS
    return min(max(value, 1), 90)
# Motivos do estoque não disponível (doc. "Envios Fulfillment").
NOT_AVAILABLE = {
    "damaged": "danificado", "damage": "danificado", "lost": "perdido", "withdrawal": "reservado para retirada",
    "internal_process": "em conferência no armazém", "transfer": "em transferência",
    "noFiscalCoverage": "sem cobertura fiscal (nota)", "no_fiscal_coverage": "sem cobertura fiscal (nota)",
    "not_supported": "não aceito no armazém",
}
CONDITIONS = {
    "arrived_damaged": "chegou danificado", "damaged_in_full": "danificado no Full ou na transportadora",
    "dimensions_exceeds": "tamanho acima do permitido", "expiration_problem": "problema de validade",
    "package_problem": "embalagem inadequada", "flammable": "inflamável", "regulation_problem": "fora da regra do produto",
    "other": "outro motivo", "multiple_identifier": "código EAN duplicado", "empty_identifier": "sem etiqueta/EAN",
    "multiple_sku": "mais de um SKU do ML", "invalid_identifier": "código errado", "return_problem": "devolvido com problema",
}


@dataclass
class FullRow:
    s: FullStock
    avg_daily: float
    blocked: list[str] = field(default_factory=list)  # "3 danificado (2 chegou danificado)"
    send_days: int = SEND_MORE_DAYS
    last_sale: datetime | None = None

    @property
    def units(self) -> int:
        return self.s.available + self.s.not_available

    @property
    def idle_days(self) -> int | None:
        return idle_days(self.last_sale)

    @property
    def days_left(self) -> float | None:
        return self.s.available / self.avg_daily if self.avg_daily > 0 else None

    @property
    def situation(self) -> tuple[str, str]:
        if self.s.error:
            return "Sem leitura", "pausado"
        if self.s.available <= 0:
            return ("Acabou no Full", "erro") if self.avg_daily > 0 else ("Sem estoque no Full", "pausado")
        if self.avg_daily <= 0:
            return "Sem venda em 30 dias", "info"
        if self.days_left is not None and self.days_left < self.send_days:
            return "Mandar mais", "atencao"
        return "Em dia", "ok"


def idle_days(last_sale: datetime | None) -> int | None:
    """Dias desde a última venda (None = nenhuma venda registrada no painel)."""
    return (utcnow() - last_sale).days if last_sale else None


def is_parked(units: int, last_sale: datetime | None) -> bool:
    """Tem unidade no Full e não vende há PARKED_DAYS dias ou mais (ou nunca vendeu)."""
    days = idle_days(last_sale)
    return units > 0 and (days is None or days >= PARKED_DAYS)


def last_sales(db: Session, channel: str, demo: bool) -> tuple[dict[int, datetime], dict[str, datetime], dict[str, datetime]]:
    """Data da última venda no marketplace: por produto, por SKU (minúsculo) e por título."""
    where = (Order.channel == channel, Order.is_demo.is_(demo), Order.kanban_status != KanbanStatus.CANCELLED)
    by_product = dict(db.execute(select(OrderItem.product_id, func.max(Order.ordered_at)).join(Order)
                                 .where(*where, OrderItem.product_id.is_not(None))
                                 .group_by(OrderItem.product_id)).all())
    by_sku: dict[str, datetime] = {}
    for sku, when in db.execute(select(OrderItem.sku, func.max(Order.ordered_at)).join(Order)
                                .where(*where, OrderItem.sku.is_not(None)).group_by(OrderItem.sku)).all():
        key = str(sku).strip().lower()
        if key and (key not in by_sku or when > by_sku[key]):
            by_sku[key] = when
    by_title = dict(db.execute(select(OrderItem.title, func.max(Order.ordered_at)).join(Order)
                               .where(*where).group_by(OrderItem.title)).all()) if demo else {}
    return by_product, by_sku, by_title


def _latest(*dates: datetime | None) -> datetime | None:
    found = [d for d in dates if d]
    return max(found) if found else None


@dataclass
class FullView:
    rows: list[FullRow]
    checked_at: datetime | None
    available: int
    blocked: int

    @property
    def parked(self) -> list[FullRow]:
        """Parados no Full: unidades lá e sem venda há PARKED_DAYS dias ou mais (mais parado primeiro)."""
        rows = [r for r in self.rows if not r.s.error and is_parked(r.units, r.last_sale)]
        return sorted(rows, key=lambda r: (r.idle_days is not None, -(r.idle_days or 0)))


def _ml_sales(db: Session, demo: bool) -> dict[str, float]:
    """Média de vendas por dia no ML, por anúncio (item_id), nos últimos SALES_DAYS dias."""
    since = utcnow() - timedelta(days=SALES_DAYS)
    by_product = dict(db.execute(select(OrderItem.product_id, func.sum(OrderItem.quantity)).join(Order).where(
        Order.channel == Channel.ML, Order.is_demo.is_(demo), Order.ordered_at >= since,
        Order.kanban_status != KanbanStatus.CANCELLED, OrderItem.product_id.is_not(None),
    ).group_by(OrderItem.product_id)).all())
    by_sku = dict(db.execute(select(OrderItem.sku, func.sum(OrderItem.quantity)).join(Order).where(
        Order.channel == Channel.ML, Order.is_demo.is_(demo), Order.ordered_at >= since,
        Order.kanban_status != KanbanStatus.CANCELLED).group_by(OrderItem.sku)).all())
    result: dict[str, float] = {}
    for li in db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.fulfillment.is_(True))):
        key = li.inventory_id or li.item_id
        units = by_product.get(li.product_id) if li.product_id else by_sku.get(li.sku or "")
        result[key] = result.get(key, 0.0) + float(units or 0) / SALES_DAYS
    return result


def _blocked(detail: list[dict]) -> list[str]:
    out = []
    for d in detail or []:
        if not d.get("quantity"):
            continue
        text = f"{d['quantity']} {NOT_AVAILABLE.get(d.get('status'), d.get('status') or 'indisponível')}"
        conds = [f"{c['quantity']} {CONDITIONS.get(c.get('condition'), c.get('condition'))}"
                 for c in d.get("conditions") or [] if c.get("quantity")]
        out.append(text + (f" ({', '.join(conds)})" if conds else ""))
    return out


def full_view(db: Session, *, demo: bool = False) -> FullView:
    sales = _ml_sales(db, demo)
    if demo:  # exemplo da simulação: os anúncios fictícios do Full casam com os pedidos pelo nome
        since = utcnow() - timedelta(days=SALES_DAYS)
        for title, units in db.execute(select(OrderItem.title, func.sum(OrderItem.quantity)).join(Order).where(
                Order.channel == Channel.ML, Order.is_demo.is_(True), Order.ordered_at >= since)
                .group_by(OrderItem.title)).all():
            sales.setdefault(f"title:{title}", float(units or 0) / SALES_DAYS)
    # Última venda de cada estoque do Full, pelo anúncio ligado (produto ou SKU).
    by_product, by_sku, by_title = last_sales(db, Channel.ML, demo)
    last: dict[str, datetime] = {}
    for li in db.scalars(select(Listing).where(Listing.channel == Channel.ML, Listing.fulfillment.is_(True))):
        when = _latest(by_product.get(li.product_id) if li.product_id else None,
                       by_sku.get((li.sku or "").strip().lower()))
        for key in {li.inventory_id or li.item_id, li.item_id}:
            if key:
                last[key] = _latest(last.get(key), when)
    rows, days = [], send_days(db, "ml")
    for s in db.scalars(select(FullStock).where(FullStock.is_demo.is_(demo))):
        avg = sales.get(s.inventory_id) or sales.get(s.item_id or "") or sales.get(f"title:{s.title}", 0.0)
        when = _latest(last.get(s.inventory_id), last.get(s.item_id or ""), by_title.get(s.title))
        rows.append(FullRow(s, avg, _blocked(s.detail), days, when))
    rank = {"erro": 0, "atencao": 1, "info": 2, "ok": 3, "pausado": 4}
    rows.sort(key=lambda r: (rank.get(r.situation[1], 5), r.days_left if r.days_left is not None else 1e9))
    checked = max((r.s.checked_at for r in rows if r.s.checked_at), default=None)
    return FullView(rows, checked, sum(r.s.available for r in rows), sum(r.s.not_available for r in rows))


def full_alerts(db: Session) -> list[AlertSpec]:
    """Acabou no Full (urgente) e acabando (mandar mais), os primeiros MAX_ALERTS + resumo."""
    specs = []
    for row in full_view(db).rows:
        label, tone = row.situation
        if tone == "erro":
            specs.append(AlertSpec(f"acabou:{row.s.inventory_id}", AlertSeverity.CRITICAL,
                                   f"Acabou no Full: {row.s.title or row.s.item_id}",
                                   f"Vendia cerca de {row.avg_daily:.1f} por dia. Mande mais unidades ao Full.".replace(".", ",", 1),
                                   "pagina"))
        elif tone == "atencao":
            specs.append(AlertSpec(f"acabando:{row.s.inventory_id}", AlertSeverity.WARNING,
                                   f"Mandar mais para o Full: {row.s.title or row.s.item_id}",
                                   f"Restam {row.s.available} no Full, para cerca de {plural(round(row.days_left), 'dia')}.",
                                   "pagina"))
    if len(specs) > MAX_ALERTS:
        rest = len(specs) - MAX_ALERTS
        specs = specs[:MAX_ALERTS] + [AlertSpec("resumo", AlertSeverity.INFO, f"Mais {plural(rest, 'aviso')} do Full",
                                                "Veja em Estoque → No Full.", "pagina")]
    return specs
