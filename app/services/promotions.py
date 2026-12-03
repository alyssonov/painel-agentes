"""Promoções do Mercado Livre com a margem no preço da promoção. Só leitura do banco.

Para cada anúncio convidado (ou já participando) de uma campanha: preço de hoje, preço na
promoção e o lucro/margem nesse preço — com a MESMA conta da Correção de preço (custo do
Onix/Olist, taxa do ML do anúncio, frete, imposto, embalagem e publicidade). Assim o dono vê, antes
de aceitar no Mercado Livre, se a promoção dá lucro.

Entrar ou sair (campanha tradicional e com co-participação) vira uma Ação proposta, aprovada nesta
mesma tela e executada pelo ActionGateway (modo simulação: nada é enviado).

Preço considerado: o da campanha; convite sem preço → o sugerido pelo ML, senão o de menor
desconto permitido. Parte paga pelo ML ("meli_pct") só é mostrada, não somada ao lucro (a conta
fica do lado seguro); o desconto nos custos por venda ("boost") é somado, porque o ML o abate da tarifa.
"""

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.models import Action, Listing, Product, Promotion, PromotionItem
from app.models.enums import ActionStatus, ActionType, Channel
from app.services.bulk_pricing import min_margin
from app.services.costs import unit_cost
from app.services.price_fix import _channels, get_ads_pct
from app.services.marketplace_fees import load_fees
from app.services.pricing_calc import Channel as PriceChannel
from app.services.pricing_calc import Costs, evaluate, flat_fee
from app.services.store_settings import get_setting, other_costs_cents

TYPE_LABELS = {
    "DEAL": "Campanha tradicional", "MARKETPLACE_CAMPAIGN": "Campanha com co-participação",
    "DOD": "Oferta do dia", "LIGHTNING": "Oferta relâmpago", "VOLUME": "Desconto por quantidade",
    "PRICE_DISCOUNT": "Desconto individual", "PRE_NEGOTIATED": "Desconto pré-acordado",
    "SELLER_CAMPAIGN": "Campanha do vendedor", "SMART": "Co-participação automática",
    "PRICE_MATCHING": "Preços competitivos", "UNHEALTHY_STOCK": "Liquidação de estoque Full",
    "SELLER_COUPON_CAMPAIGN": "Cupom do vendedor",
}
ACTIONABLE = {"DEAL", "MARKETPLACE_CAMPAIGN"}  # tipos em que o painel propõe entrar/sair
STATUS_LABELS = {"candidate": "Convite", "pending": "Agendado", "started": "Participando"}
TABS = [("convites", "Convites"), ("participando", "Participando"), ("todos", "Todos")]
VERDICTS = {"ok": "Vale a pena", "apertado": "Margem baixa", "prejuizo": "Dá prejuízo", "sem_custo": "Sem custo"}


@dataclass
class PromoRow:
    promotion: Promotion
    item: PromotionItem
    title: str
    current_cents: int | None  # preço de hoje
    promo_cents: int | None  # preço na promoção
    price_source: str  # "campanha" | "sugerido" | "menor desconto"
    profit_cents: int | None = None
    margin_pct: float | None = None
    current_margin_pct: float | None = None
    verdict: str = "sem_custo"
    estimated_fee: bool = False
    action: Action | None = None  # proposta esperando aprovação (ou que falhou)

    @property
    def can_join(self) -> bool:
        return self.promotion.type in ACTIONABLE and self.item.status == "candidate" and self.action is None

    @property
    def can_leave(self) -> bool:
        return self.promotion.type in ACTIONABLE and self.item.status in ("pending", "started") and self.action is None

    @property
    def needs_price(self) -> bool:
        """Na tradicional o vendedor escolhe o preço (dentro da faixa); na co-participação não."""
        return self.promotion.type == "DEAL"

    @property
    def type_label(self) -> str:
        return TYPE_LABELS.get(self.promotion.type, self.promotion.type.replace("_", " ").title())

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.item.status or "", self.item.status or "—")

    @property
    def discount_pct(self) -> float | None:
        base = self.current_cents or self.item.original_price_cents
        if not base or not self.promo_cents:
            return None
        return (1 - self.promo_cents / base) * 100


@dataclass
class PromotionsView:
    rows: list[PromoRow]
    counts: dict[str, int] = field(default_factory=dict)
    floor_pct: float = 15.0
    checked_at: datetime | None = None


def _promo_price(item: PromotionItem) -> tuple[int | None, str]:
    if item.price_cents:
        return item.price_cents, "campanha"
    if item.suggested_cents:
        return item.suggested_cents, "sugerido"
    if item.max_cents:
        return item.max_cents, "menor desconto"
    return None, ""


def promotions_view(db: Session, *, tab: str = "convites", demo: bool = False) -> PromotionsView:
    floor = min_margin(db)
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    ads = get_ads_pct(db)
    channel_for = _channels(db)
    promos = {p.external_id: p for p in db.scalars(select(Promotion).where(
        Promotion.channel == Channel.ML, Promotion.is_demo.is_(demo)))}
    listings: dict[str, Listing] = {}
    for listing in db.scalars(select(Listing).where(Listing.channel == Channel.ML)):
        listings.setdefault(listing.item_id, listing)
    proposals = {}
    for a in db.scalars(select(Action).where(Action.type == ActionType.PROMOTION,
                                             Action.status.in_([ActionStatus.PENDING, ActionStatus.FAILED]))):
        proposals[(a.payload.get("promotion_id"), a.payload.get("item_id"))] = a
    rows, counts = [], {"convites": 0, "participando": 0, "todos": 0}
    now = utcnow()
    for item in db.scalars(select(PromotionItem).where(PromotionItem.promotion_id.in_(list(promos)),
                                                       PromotionItem.is_demo.is_(demo))):
        promo = promos[item.promotion_id]
        if item.status == "candidate" and promo.deadline_date and promo.deadline_date < now:
            continue  # convite vencido
        listing = listings.get(item.item_id)
        product = db.get(Product, listing.product_id) if listing and listing.product_id else None
        if product is None and demo and item.item_id.startswith("DEMO-"):
            product = db.scalar(select(Product).where(Product.sku == item.item_id[5:], Product.is_demo.is_(True)))
        current = (listing.price_cents if listing else None) or item.original_price_cents
        price, source = _promo_price(item)
        title = listing.title if listing else (product.name if product else item.item_id)
        row = PromoRow(promo, item, title, current, price, source)
        row.action = proposals.get((item.promotion_id, item.item_id))
        cost = unit_cost(product, db) if product else 0
        if cost and price:
            if listing:
                pchannel, row.estimated_fee = channel_for(listing)
            else:
                pchannel = PriceChannel("Mercado Livre", flat_fee(float(load_fees(db)["ml_classico"]["fallback_pct"])))
                row.estimated_fee = True
            costs = Costs(cost_cents=cost, tax_pct=tax, other_cents=other, ads_pct=ads)
            result = evaluate(costs, pchannel, price)
            row.profit_cents = result.profit_cents + (item.boost_cents or 0)
            row.margin_pct = row.profit_cents / price * 100
            if current:
                row.current_margin_pct = evaluate(costs, pchannel, current).margin_pct
            row.verdict = "prejuizo" if row.profit_cents < 0 else ("apertado" if row.margin_pct < floor else "ok")
        group = "convites" if item.status == "candidate" else "participando"
        counts[group] += 1
        counts["todos"] += 1
        if tab == "todos" or tab == group:
            rows.append(row)
    order = {"prejuizo": 0, "apertado": 1, "ok": 2, "sem_custo": 3}
    rows.sort(key=lambda r: (order[r.verdict], r.promotion.deadline_date or datetime.max, r.title))
    checked = max((p.checked_at for p in promos.values()), default=None)
    return PromotionsView(rows, counts, floor, checked)
