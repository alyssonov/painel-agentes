"""Concorrentes de olho: preço do concorrente x o meu, e a margem se eu igualar. Só leitura.

Os anúncios acompanhados são lidos pelo app/sync/ml_competitors.py (GET /items/{id}, público).
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CompetitorWatch, Listing, Product
from app.models.enums import Channel
from app.services.bulk_pricing import min_margin
from app.services.costs import unit_cost
from app.services.marketplace_fees import load_fees
from app.services.price_fix import _channels, get_ads_pct
from app.services.pricing_calc import Channel as PriceChannel
from app.services.pricing_calc import Costs, evaluate, flat_fee
from app.services.store_settings import get_setting, other_costs_cents


@dataclass
class CompetitorRow:
    watch: CompetitorWatch
    product: Product | None
    my_listing: Listing | None
    my_price_cents: int | None
    margin_at_their_price: float | None = None  # minha margem se eu igualar o preço dele
    profit_at_their_price: int | None = None
    verdict: str = ""  # mais_barato | mais_caro | igual | sem_comparar

    @property
    def diff_cents(self) -> int | None:
        w = self.watch
        return (self.my_price_cents - w.price_cents) if (self.my_price_cents and w.price_cents) else None

    @property
    def change_cents(self) -> int | None:
        w = self.watch
        return (w.price_cents - w.previous_price_cents) if (w.price_cents and w.previous_price_cents) else None


@dataclass
class CompetitorsView:
    rows: list[CompetitorRow]
    floor: float
    checked_at: datetime | None


def competitors_view(db: Session, *, demo: bool = False) -> CompetitorsView:
    floor = min_margin(db)
    tax = float(get_setting(db, "tax_rate_pct") or 0)
    other = other_costs_cents(db)
    ads = get_ads_pct(db)
    channel_for = _channels(db)
    rows = []
    for w in db.scalars(select(CompetitorWatch).where(CompetitorWatch.is_demo.is_(demo))
                        .order_by(CompetitorWatch.created_at)):
        product = db.get(Product, w.product_id) if w.product_id else None
        listing = None
        if product:
            listing = min((li for li in db.scalars(select(Listing).where(
                Listing.product_id == product.id, Listing.channel == Channel.ML, Listing.status == "active"))
                if li.price_cents), key=lambda li: li.price_cents, default=None)
        mine = listing.price_cents if listing else (product.price_cents if demo and product else None)
        row = CompetitorRow(w, product, listing, mine)
        if row.diff_cents is None:
            row.verdict = "sem_comparar"
        else:
            row.verdict = "igual" if row.diff_cents == 0 else ("mais_caro" if row.diff_cents > 0 else "mais_barato")
        cost = unit_cost(product, db) if product else 0
        if cost and w.price_cents:
            if listing:
                pchannel, _estimated = channel_for(listing)
            else:
                pchannel = PriceChannel("Mercado Livre", flat_fee(float(load_fees(db)["ml_classico"]["fallback_pct"])))
            result = evaluate(Costs(cost_cents=cost, tax_pct=tax, other_cents=other, ads_pct=ads), pchannel,
                              w.price_cents)
            row.profit_at_their_price, row.margin_at_their_price = result.profit_cents, result.margin_pct
        rows.append(row)
    order = {"mais_caro": 0, "igual": 1, "mais_barato": 2, "sem_comparar": 3}
    rows.sort(key=lambda r: (order[r.verdict], -(r.diff_cents or 0)))
    checked = max((r.watch.checked_at for r in rows if r.watch.checked_at), default=None)
    return CompetitorsView(rows, floor, checked)
