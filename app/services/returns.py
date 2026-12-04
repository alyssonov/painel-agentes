"""Devoluções e reclamações dos dois marketplaces: quantas, quanto, por quê e de quais produtos.

Só leitura do banco. Fontes:
- Mercado Livre: reclamações (claims) lidas em app/sync/ml_reviews.py e ml_postsale.py — o
  motivo vem da explicação do Mercado Livre (claim_reasons); o valor é o do pedido.
- Shopee: devoluções/reembolsos lidos em app/sync/shopee_returns.py — motivo, valor do
  reembolso e itens devolvidos.
Reclamações de cancelamento (cancel_sale / cancel_purchase) não entram: não são devolução.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.db import utcnow
from app.core.timeutil import to_local
from app.models import Claim, ClaimReason, Order, Product
from app.models.enums import CHANNEL_LABELS, Channel, KanbanStatus

PERIODS = {"30": "Últimos 30 dias", "60": "Últimos 60 dias", "90": "Últimos 90 dias"}
NOT_RETURN = {"cancel_sale", "cancel_purchase"}

# Motivos da Shopee (Data Definition "ReturnReason") em português simples.
SHOPEE_REASONS = {
    "WRONG_ITEM": "Item errado", "ITEM_WRONGDAMAGED": "Item errado", "WRONG_SIZE": "Não serviu (tamanho)",
    "ITEM_NOT_FIT": "Não serviu",
    "SUSPICIOUS_PARCEL": "Pacote suspeito (violado ou vazio)", "NONRECEIPT": "Não recebeu",
    "EXPIRED_PRODUCT": "Produto vencido", "COUNTERFEIT": "Produto falsificado",
    "ITEM_DAMAGED": "Produto danificado", "PHYSICAL_DMG": "Produto danificado", "DAMAGED_OTHERS": "Produto danificado",
    "FUNCTIONAL_DMG": "Defeito de funcionamento", "ITEM_MISSING": "Item faltando",
    "INCOMPLETE_PRODUCT": "Item faltando", "NOT_RECEIPT": "Não recebeu", "PARCEL_NOT_DELIVERED": "Não recebeu",
    "CHANGE_MIND": "Mudou de ideia", "MUTUAL_AGREE": "Acordo com o comprador",
    "DIFFERENT_DESCRIPTION": "Diferente do anúncio", "EXPECTATION_FAILED": "Diferente do anúncio",
    "ITEM_FAKE": "Produto falsificado", "OTHER": "Outro motivo", "NONE": "Outro motivo",
}
# Situação: aberta (alguém precisa agir), concluída ou recusada/cancelada.
OPEN = {"opened", "requested", "processing", "judging", "seller_dispute"}
REFUSED = {"cancelled"}
STATUS_LABELS = {
    "opened": "Em andamento", "closed": "Encerrada", "requested": "Pedida", "processing": "Em processamento",
    "judging": "Em análise", "seller_dispute": "Contestada", "accepted": "Aceita", "cancelled": "Cancelada",
}
TABS = {"todas": "Todas", "abertas": "Em aberto", "concluidas": "Concluídas", "recusadas": "Canceladas"}


def reason_label(claim: Claim, ml_reasons: dict[str, str]) -> str:
    code = claim.reason_id or ""
    if claim.channel == Channel.SHOPEE:
        if code in SHOPEE_REASONS:
            return SHOPEE_REASONS[code]
        if "SIZE" in code:
            return "Não serviu (tamanho)"
        if "NOT_FIT" in code:
            return "Não serviu"
        if "SUSPICIOUS" in code:
            return "Pacote suspeito (violado ou vazio)"
        return code.replace("_", " ").capitalize() if code else "Outro motivo"
    text = ml_reasons.get(code)
    if text:
        return text
    if code.startswith("PNR"):
        return "Não recebeu"
    if code.startswith("PDD"):
        return "Defeito ou diferente do anunciado"
    return "Outro motivo"


def tab_of(claim: Claim) -> str:
    if claim.status in OPEN:
        return "abertas"
    if claim.status in REFUSED:
        return "recusadas"
    return "concluidas"


@dataclass
class ReturnRow:
    claim: Claim
    channel_label: str
    reason: str
    value: int
    when: datetime
    products: list[tuple[str, str]]  # (sku, nome)
    status_label: str
    tab: str


@dataclass
class ProductReturns:
    sku: str
    name: str
    count: int = 0
    reasons: dict[str, int] = field(default_factory=dict)

    @property
    def main_reason(self) -> tuple[str, int]:
        return max(self.reasons.items(), key=lambda kv: kv[1]) if self.reasons else ("—", 0)


@dataclass
class ChannelRate:
    label: str
    returns: int
    orders: int

    @property
    def pct(self) -> float | None:
        return self.returns / self.orders * 100 if self.orders else None


@dataclass
class ReturnsView:
    days: int
    rows: list[ReturnRow]
    total: int
    open: int
    value: int
    orders: int
    channels: list[ChannelRate]
    reasons: list[tuple[str, int]]
    products: list[ProductReturns]
    tab_counts: dict[str, int]

    @property
    def rate(self) -> float | None:
        return self.total / self.orders * 100 if self.orders else None


def returns_view(db: Session, *, days: int = 30, channel: str = "", tab: str = "todas", reason: str = "",
                 demo: bool = False) -> ReturnsView:
    since = utcnow() - timedelta(days=days)
    query = select(Claim).where(Claim.is_demo.is_(demo), Claim.opened_at >= since).order_by(Claim.opened_at.desc())
    if channel in (Channel.ML, Channel.SHOPEE):
        query = query.where(Claim.channel == channel)
    claims = [c for c in db.scalars(query) if c.type not in NOT_RETURN]
    ml_reasons = {r.reason_id: (r.detail or r.name or "") for r in db.scalars(select(ClaimReason))}
    refs = {(c.channel, c.order_ref) for c in claims if c.order_ref}
    orders: dict[tuple[str, str], Order] = {}
    for ch in (Channel.ML, Channel.SHOPEE):
        wanted = [ref for c, ref in refs if c == ch]
        for i in range(0, len(wanted), 500):
            for o in db.scalars(select(Order).where(Order.channel == ch, Order.external_id.in_(wanted[i:i + 500]))
                                .options(selectinload(Order.items))):
                orders[(ch, o.external_id)] = o
    skus = {it.get("sku") for c in claims for it in (c.items or []) if it.get("sku")}
    names = {p.sku: p.name for p in db.scalars(select(Product).where(Product.sku.in_(list(skus))))} if skus else {}

    rows: list[ReturnRow] = []
    by_product: dict[str, ProductReturns] = {}
    by_reason: dict[str, int] = {}
    tab_counts = {k: 0 for k in TABS}
    value = 0
    for c in claims:
        label = reason_label(c, ml_reasons)
        order = orders.get((c.channel, c.order_ref or ""))
        if c.items:
            products = [(it.get("sku") or "", names.get(it.get("sku") or "") or it.get("name") or "") for it in c.items]
        elif order is not None:
            products = [(i.sku, i.title) for i in order.items]
        else:
            products = []
        amount = c.refund_cents if c.refund_cents is not None else (order.items_total_cents if order else 0)
        label_channel = CHANNEL_LABELS.get(Channel(c.channel), c.channel) if c.channel in set(Channel) else c.channel
        row = ReturnRow(c, label_channel, label, amount or 0, to_local(c.opened_at) if c.opened_at else None,
                        products, STATUS_LABELS.get(c.status, c.status), tab_of(c))
        # Totais e motivos: todas do período (o filtro de motivo só afeta produtos e lista).
        value += row.value
        tab_counts["todas"] += 1
        tab_counts[row.tab] += 1
        by_reason[label] = by_reason.get(label, 0) + 1
        if reason and label != reason:
            continue
        for sku, name in {p for p in products if p[0] or p[1]}:
            entry = by_product.setdefault(sku or name, ProductReturns(sku, name))
            entry.count += 1
            entry.reasons[label] = entry.reasons.get(label, 0) + 1
        if tab == "todas" or row.tab == tab:
            rows.append(row)

    order_counts = dict(db.execute(
        select(Order.channel, func.count()).where(Order.is_demo.is_(demo), Order.ordered_at >= since,
                                                  Order.kanban_status != KanbanStatus.CANCELLED)
        .group_by(Order.channel)).all())
    channels = [ChannelRate(CHANNEL_LABELS[ch], sum(1 for c in claims if c.channel == ch),
                            int(order_counts.get(ch, 0)))
                for ch in (Channel.ML, Channel.SHOPEE) if not channel or channel == ch]
    return ReturnsView(days=days, rows=rows, total=tab_counts["todas"], open=tab_counts["abertas"], value=value,
                       orders=sum(ch.orders for ch in channels), channels=channels,
                       reasons=sorted(by_reason.items(), key=lambda kv: -kv[1]),
                       products=sorted(by_product.values(), key=lambda p: -p.count)[:15], tab_counts=tab_counts)
