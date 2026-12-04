"""Catálogo do Mercado Livre: quem está ganhando, o preço para ganhar e a margem nesse preço.

Leitura em app/sync/ml_catalog.py (GET /items/{id}/price_to_win). Mudar o preço continua sendo
uma Ação proposta (ActionGateway), aprovada em Estoque e preços, como na precificação em massa.
"""

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.alerts import AlertSpec
from app.core.money import format_brl
from app.models import CatalogCompetition, Listing, PriceReference, Product
from app.models.enums import AlertSeverity, Channel
from app.services.bulk_pricing import min_margin
from app.services.costs import unit_cost
from app.services.price_fix import _channels, get_ads_pct
from app.services.pricing_calc import Costs, evaluate
from app.services.store_settings import get_setting, other_costs_cents
from app.core.text import plural

STATUS = {
    "winning": ("Ganhando", "ok"),
    "sharing_first_place": ("Dividindo o 1º lugar", "info"),
    "competing": ("Perdendo", "atencao"),
    "listed": ("Só listado (não disputa)", "pausado"),
}
VISITS = {"maximum": "todas as visitas", "medium": "parte das visitas", "minimum": "poucas visitas"}
# Motivos da doc. "Competição" (campo reason), em português simples.
REASONS = {
    "non_trusted_seller": "Conta ainda sem histórico de confiança para o catálogo",
    "reputation_below_threshold": "Reputação abaixo do mínimo para ganhar",
    "winner_has_better_reputation": "O vencedor tem reputação melhor",
    "manufacturing_time": "O prazo de fabricação/disponibilidade atrapalha",
    "temporarily_winning_manufacturing_time": "Ganhando por pouco tempo (prazo de fabricação)",
    "temporarily_competing_manufacturing_time": "Disputando por pouco tempo (prazo de fabricação)",
    "temporarily_winning_reputation_below_threshold": "Ganhando por pouco tempo (reputação)",
    "temporarily_competing_reputation_below_threshold": "Disputando por pouco tempo (reputação)",
    "item_paused": "Anúncio pausado",
    "item_not_opted_in": "Anúncio não entrou na disputa do catálogo",
    "shipping_mode": "Forma de envio não aceita no catálogo",
    "newbie_program_seller": "Loja no programa de vendedores novos",
}
# Vantagens (boosts) que contam na disputa.
BOOSTS = {
    "fulfillment": "Full",
    "free_installments": "Parcelamento sem juros",
    "free_shipping": "Frete grátis",
    "shipping_collect": "Coleta",
    "same_day_shipping": "Envio no mesmo dia",
    "shipping_quarantine": "Envio sem atraso (quarentena)",
}
BOOST_STATUS = {"boosted": "tem", "not_boosted": "não tem", "opportunity": "oportunidade", "not_apply": "não se aplica"}
MAX_ALERTS = 5


def reason_text(code: str) -> str:
    return REASONS.get(code) or code.replace("_", " ")


@dataclass
class CatalogRow:
    c: CatalogCompetition
    listing: Listing | None
    product: Product | None
    ref: PriceReference | None
    margin_now: float | None = None
    margin_to_win: float | None = None
    profit_to_win: int | None = None
    opportunities: list[str] = field(default_factory=list)
    has: list[str] = field(default_factory=list)

    @property
    def label(self) -> tuple[str, str]:
        return STATUS.get(self.c.status or "", (self.c.status or "Sem leitura", "pausado"))

    @property
    def can_propose(self) -> str | None:
        """None = pode propor o preço para ganhar; senão, o motivo de não poder."""
        if not self.c.price_to_win_cents:
            return "sem preço para ganhar"
        if self.ref is None:
            return "sem referência de preço lida (aguarde a próxima leitura)"
        if self.ref.automated:
            return "automatização de preços do ML ligada"
        if self.ref.has_variations or getattr(self.ref, "promoted", False):
            return "anúncio com variações ou em promoção"
        return None


@dataclass
class CatalogView:
    rows: list[CatalogRow]
    floor: float
    checked_at: datetime | None
    counts: dict[str, int]


def catalog_view(db: Session, *, demo: bool = False) -> CatalogView:
    floor = min_margin(db)
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    ads = get_ads_pct(db)
    channel_for = _channels(db)
    listings: dict[str, Listing] = {}
    for li in db.scalars(select(Listing).where(Listing.channel == Channel.ML)):
        listings.setdefault(li.item_id, li)
    refs = {r.item_id: r for r in db.scalars(select(PriceReference).where(PriceReference.channel == Channel.ML))}
    rows = []
    counts = {k: 0 for k in STATUS}
    order = {"competing": 0, "sharing_first_place": 1, "listed": 2, "winning": 3}
    for c in db.scalars(select(CatalogCompetition).where(CatalogCompetition.is_demo.is_(demo))):
        listing = listings.get(c.item_id)
        product = db.get(Product, listing.product_id) if listing and listing.product_id else None
        row = CatalogRow(c, listing, product, refs.get(c.item_id))
        if c.status:
            counts[c.status] = counts.get(c.status, 0) + 1
        for b in c.boosts or []:
            name = BOOSTS.get(b.get("id"), b.get("id"))
            if b.get("status") == "opportunity":
                row.opportunities.append(name)
            elif b.get("status") == "boosted":
                row.has.append(name)
        cost = unit_cost(product, db) if product else 0
        if cost and listing:
            pchannel, _estimated = channel_for(listing)
            costs = Costs(cost_cents=cost, tax_pct=tax, other_cents=other, ads_pct=ads)
            if c.price_cents:
                row.margin_now = evaluate(costs, pchannel, c.price_cents).margin_pct
            if c.price_to_win_cents:
                result = evaluate(costs, pchannel, c.price_to_win_cents)
                row.margin_to_win, row.profit_to_win = result.margin_pct, result.profit_cents
        rows.append(row)
    rows.sort(key=lambda r: (order.get(r.c.status or "", 4), r.c.title or ""))
    checked = max((r.c.checked_at for r in rows if r.c.checked_at), default=None)
    return CatalogView(rows, floor, checked, counts)


def catalog_alerts(db: Session) -> list[AlertSpec]:
    """Aviso por anúncio que está perdendo o catálogo (os primeiros MAX_ALERTS + resumo)."""
    specs = []
    losing = list(db.scalars(select(CatalogCompetition).where(
        CatalogCompetition.is_demo.is_(False), CatalogCompetition.status == "competing")
        .order_by(CatalogCompetition.title)))
    for c in losing[:MAX_ALERTS]:
        lost = c.previous_status in ("winning", "sharing_first_place")
        title = (f"Perdeu o catálogo: {c.title or c.item_id}" if lost
                 else f"Fora do 1º lugar no catálogo: {c.title or c.item_id}")
        if c.price_to_win_cents:
            detail = (f"Para ganhar: {format_brl(c.price_to_win_cents)} (hoje {format_brl(c.price_cents or 0)}).")
        else:
            detail = "; ".join(reason_text(r) for r in c.reasons or []) or "O vencedor tem condições melhores."
        specs.append(AlertSpec(f"perdendo:{c.item_id}", AlertSeverity.WARNING, title,
                               detail + " Veja em Precificação → Catálogo.", "pagina"))
    if len(losing) > MAX_ALERTS:
        specs.append(AlertSpec("resumo", AlertSeverity.INFO, f"Mais {plural(len(losing) - MAX_ALERTS, 'anúncio')} perdendo o catálogo",
                               "Veja a lista em Precificação → Catálogo.", "pagina"))
    return specs
