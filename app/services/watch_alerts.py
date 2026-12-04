"""Avisos de vigilância de preço e devolução (dicas 3 e 9 do dono, 04/12/2026). Só leitura.

- **Preço abaixo do custo:** produto ativo cujo preço de venda no Olist é menor que o custo
  (Onix, senão Olist). Quase sempre é cadastro desatualizado; corrige-se no Olist.
- **Produto que volta muito:** produto com taxa de devolução bem acima da média da loja
  (mais de 3× a média e pelo menos 8%), com 3 devoluções ou mais nos últimos 60 dias.
Os dois entram em "O que pede atenção hoje" pela rodada do agente de margem.
"""

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.alerts import AlertSpec
from app.core.db import utcnow
from app.core.money import format_brl, format_pct
from app.core.text import plural
from app.models import Order, OrderItem, Product
from app.models.enums import AlertSeverity, KanbanStatus
from app.services.costs import onix_costs
from app.services.returns import returns_view

MAX_ALERTS = 6
RETURNS_DAYS = 60
RETURNS_MIN = 3          # devoluções mínimas para avisar
RETURNS_MIN_PCT = 8.0    # taxa mínima (%) para avisar
RETURNS_TIMES_AVG = 3.0  # quantas vezes acima da média da loja


def _with_summary(specs: list[AlertSpec], what: tuple[str, str], where: str) -> list[AlertSpec]:
    if len(specs) <= MAX_ALERTS:
        return specs
    rest = len(specs) - MAX_ALERTS
    return specs[:MAX_ALERTS] + [AlertSpec("resumo", AlertSeverity.INFO, f"Mais {plural(rest, *what)}", where,
                                           "pagina")]


@dataclass
class BelowCost:
    product: Product
    cost: int

    @property
    def gap(self) -> int:
        return self.cost - self.product.price_cents


def below_cost(db: Session, *, demo: bool = False) -> list[BelowCost]:
    onix = onix_costs(db)
    rows = []
    for p in db.scalars(select(Product).where(Product.is_demo.is_(demo), Product.is_active.is_(True),
                                              Product.price_cents > 0)):
        if p.variation_kind == "P":
            continue  # o "pai" das variações não tem preço próprio
        cost = onix.get(p.id) or p.cost_cents or 0
        if cost > p.price_cents:
            rows.append(BelowCost(p, cost))
    rows.sort(key=lambda r: -r.gap)
    return rows


def below_cost_alerts(db: Session, *, demo: bool = False) -> list[AlertSpec]:
    specs = [AlertSpec(f"abaixo:{r.product.id}", AlertSeverity.WARNING,
                       f"Preço abaixo do custo: {r.product.name}",
                       f"Preço no Olist {format_brl(r.product.price_cents)}, custo {format_brl(r.cost)}. "
                       "Confira o cadastro no Olist.", "produto")
             for r in below_cost(db, demo=demo)]
    return _with_summary(specs, ("produto com preço abaixo do custo", "produtos com preço abaixo do custo"), "Confira preço e custo no Olist.")


@dataclass
class ReturnsTooMuch:
    sku: str
    name: str
    returns: int
    sold: int
    reason: str

    @property
    def pct(self) -> float:
        return self.returns / self.sold * 100 if self.sold else 0.0


def returns_too_much(db: Session, *, demo: bool = False, days: int = RETURNS_DAYS) -> tuple[list[ReturnsTooMuch], float | None]:
    """Produtos que voltam muito e a taxa média da loja no período (devoluções ÷ pedidos)."""
    view = returns_view(db, days=days, demo=demo)
    avg = view.rate
    candidates = [p for p in view.products if p.sku and p.count >= RETURNS_MIN]
    if not candidates:
        return [], avg
    since = utcnow() - timedelta(days=days)
    sold = dict(db.execute(
        select(OrderItem.sku, func.count(func.distinct(OrderItem.order_id))).join(Order, Order.id == OrderItem.order_id)
        .where(Order.is_demo.is_(demo), Order.ordered_at >= since, Order.kanban_status != KanbanStatus.CANCELLED,
               OrderItem.sku.in_([p.sku for p in candidates]))
        .group_by(OrderItem.sku)).all())
    limit = max((avg or 0) * RETURNS_TIMES_AVG, RETURNS_MIN_PCT)
    rows = []
    for p in candidates:
        n = int(sold.get(p.sku, 0))
        row = ReturnsTooMuch(p.sku, p.name, p.count, max(n, p.count), p.main_reason[0])
        if row.pct > limit:
            rows.append(row)
    rows.sort(key=lambda r: -r.pct)
    return rows, avg


def returns_alerts(db: Session, *, demo: bool = False) -> list[AlertSpec]:
    rows, avg = returns_too_much(db, demo=demo)
    media = f" (média da loja: {format_pct(avg)})" if avg is not None else ""
    specs = [AlertSpec(f"volta:{r.sku}", AlertSeverity.WARNING, f"Volta muito: {r.name or r.sku}",
                       f"{plural(r.returns, 'devolução', 'devoluções')} em {plural(r.sold, 'venda')} "
                       f"({format_pct(r.pct)}){media} nos últimos {RETURNS_DAYS} dias. "
                       f"Motivo mais comum: {r.reason}.", "produto")
             for r in rows]
    return _with_summary(specs, ("produto que volta muito", "produtos que voltam muito"), "Veja em Pós-venda → Devoluções.")
