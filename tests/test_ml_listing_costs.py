"""Custos reais por anúncio do ML (tarifa + frete) e uso na Correção de preço."""

from datetime import datetime

from app.core.db import utcnow
from app.models import Listing, PriceReference, Product
from app.models.enums import Channel
from app.services import price_fix
from app.sync.ml_prices import sync_listing_costs


class FakeClient:
    """Cliente falso: só GET, sem rede."""

    def __init__(self):
        self.calls = []

    def get_items_full(self, ids):
        self.calls.append(("items", tuple(ids)))
        return [{"id": i, "price": 100.0, "listing_type_id": "gold_special", "category_id": "MLB1",
                 "shipping": {"logistic_type": "xd_drop_off"}} for i in ids]

    def get_listing_prices(self, price, listing_type, *, category_id=None, logistic_type=None):
        return {"sale_fee_details": {"percentage_fee": 11.5, "fixed_fee": 0}}

    def get_free_shipping_cost(self, user_id, item_id):
        return {"coverage": {"all_country": {"list_cost": 21.9}}}


class Account:
    extra: dict = {}


def _listing(db, item="MLB5", price=10000, cost=4000):
    p = Product(sku="SKU-" + item, name="Peça " + item, cost_cents=cost)
    db.add(p)
    db.flush()
    db.add(Listing(channel=Channel.ML, external_id=item, item_id=item, title=p.name, price_cents=price,
                   status="active", product_id=p.id, synced_at=utcnow()))
    db.commit()
    return p


def test_sincroniza_tarifa_e_frete_e_nao_repete(db):
    _listing(db)
    client = FakeClient()
    started = datetime(2026, 12, 9, 12)
    assert sync_listing_costs(db, client, Account(), "123", started) == 1
    ref = db.query(PriceReference).one()
    assert (ref.fee_pct, ref.fee_fixed_cents, ref.ship_cost_cents, ref.costs_price_cents) == (11.5, 0, 2190, 10000)
    # Mesmo preço e menos de 12 h: não relê.
    assert sync_listing_costs(db, client, Account(), "123", started) == 0
    # Preço mudou: relê.
    db.query(Listing).one().price_cents = 12000
    db.commit()
    assert sync_listing_costs(db, client, Account(), "123", started) == 1


def test_correcao_usa_custos_reais_e_deixa_de_ser_estimativa(db):
    _listing(db)
    rows = price_fix.build(db, target_pct=10, ending_90=False)
    assert rows[0].estimated_fee  # sem venda e sem custos do ML: estimativa
    sync_listing_costs(db, FakeClient(), Account(), "123", datetime(2026, 12, 9, 12))
    row = price_fix.build(db, target_pct=10, ending_90=False)[0]
    assert not row.estimated_fee
    assert row.ideal_calc.margin_pct >= 10 - 1e-6
    assert row.inputs[1].shipping_cents == 2190
