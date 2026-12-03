"""Promoções do Mercado Livre: leitura (API simulada) e margem no preço da promoção."""

from datetime import timedelta

import httpx
import respx
from sqlalchemy import select

from app.core.db import get_sessionmaker, utcnow
from app.integrations.mercadolivre.auth import MLTokenProvider
from app.integrations.mercadolivre.client import MLClient
from app.models import Listing, Promotion, PromotionItem
from app.models.enums import Channel
from app.services.promotions import promotions_view
from app.sync.ml_promotions import sync_promotions
from tests.olist_helpers import connect_account
from tests.test_ml import connect_ml, ml_env  # noqa: F401 - fixture
from tests.test_phase4 import product

API = "https://api.mercadolibre.com"


def _client():
    return MLClient(MLTokenProvider(get_sessionmaker()), sleep=lambda _s: None)


@respx.mock
def test_le_campanhas_e_itens_com_paginacao(db, ml_env):  # noqa: F811
    respx.get(f"{API}/seller-promotions/users/123").mock(return_value=httpx.Response(200, json={
        "results": [
            {"id": "P-MLB1", "type": "DEAL", "status": "pending", "name": "Natal",
             "start_date": "2026-12-10T03:00:00Z", "finish_date": "2026-12-26T02:00:00Z",
             "deadline_date": "2026-12-09T01:00:00Z"},
            {"id": "P-MLB2", "type": "SMART", "status": "finished", "name": "Velha"}],
        "paging": {"offset": 0, "limit": 50, "total": 2}}))
    items = respx.get(f"{API}/seller-promotions/promotions/P-MLB1/items").mock(side_effect=lambda r: httpx.Response(
        200, json={"results": [{"id": "MLB9", "status": "candidate", "price": 0, "original_price": 100,
                                "suggested_discounted_price": 89.9, "max_discounted_price": 95}],
                   "searchAfter": "abc"} if not r.url.params.get("search_after") else
        {"results": [{"id": "MLB8", "status": "started", "price": 80, "original_price": 100,
                      "meli_percentage": 3, "seller_percentage": 7, "boosted_offer": True,
                      "discount_meli_boost_amount": 2.5}], "paging": {}}))
    account = connect_ml(db)
    assert sync_promotions(db, _client(), account, "123", utcnow()) == 2
    assert items.calls.last.request.url.params["search_after"] == "abc"
    assert items.calls.last.request.url.params["promotion_type"] == "DEAL"
    assert items.calls.last.request.url.params["app_version"] == "v2"
    promo = db.scalar(select(Promotion))
    assert (promo.external_id, promo.name, promo.deadline_date.day) == ("P-MLB1", "Natal", 9)
    rows = {i.item_id: i for i in db.scalars(select(PromotionItem))}
    assert rows["MLB9"].price_cents is None and rows["MLB9"].suggested_cents == 8990
    assert (rows["MLB8"].price_cents, rows["MLB8"].meli_pct, rows["MLB8"].boost_cents) == (8000, 3.0, 250)
    # Só a cada 6 horas; campanha que some da lista é apagada.
    assert sync_promotions(db, _client(), account, "123", utcnow()) == 0
    respx.get(f"{API}/seller-promotions/users/123").mock(return_value=httpx.Response(200, json={
        "results": [], "paging": {"total": 0}}))
    assert sync_promotions(db, _client(), account, "123", utcnow() + timedelta(hours=7)) == 0
    assert db.scalar(select(Promotion)) is None and db.scalar(select(PromotionItem)) is None


def _promo(db, item_status, **item):
    db.add(Promotion(channel=Channel.ML, external_id="P-1", type="DEAL", name="Natal", checked_at=utcnow(),
                     deadline_date=utcnow() + timedelta(days=3)))
    db.add(PromotionItem(promotion_id="P-1", item_id="MLB1", status=item_status, checked_at=utcnow(),
                         original_price_cents=10000, **item))


def test_margem_no_preco_da_promocao(logged_client, db):
    connect_account(db)
    p = product(db, "PRO-1", cost=4000, price=10000)
    db.add(Listing(channel=Channel.ML, external_id="MLB1", item_id="MLB1", sku="PRO-1", product_id=p.id,
                   title="Bagageiro CG", price_cents=10000, status="active", synced_at=utcnow()))
    _promo(db, "candidate", suggested_cents=6000)
    db.commit()
    v = promotions_view(db)
    row = v.rows[0]
    assert row.promo_cents == 6000 and row.price_source == "sugerido" and round(row.discount_pct) == 40
    assert row.margin_pct < row.current_margin_pct and row.verdict in ("apertado", "prejuizo")
    assert v.counts == {"convites": 1, "participando": 0, "todos": 1}
    assert promotions_view(db, tab="participando").rows == []
    html = logged_client.get("/precificacao/promocoes").text
    assert "Bagageiro CG" in html and "Semana" not in html and "aceitar até" in html


def test_convite_vencido_some_e_boost_entra_no_lucro(db):
    connect_account(db)
    p = product(db, "PRO-2", cost=4000, price=10000)
    db.add(Listing(channel=Channel.ML, external_id="MLB1", item_id="MLB1", sku="PRO-2", product_id=p.id,
                   title="Retrovisor", price_cents=10000, status="active", synced_at=utcnow()))
    _promo(db, "started", price_cents=9000)
    db.commit()
    without = promotions_view(db, tab="todos").rows[0].profit_cents
    db.scalar(select(PromotionItem)).boost_cents = 300
    db.commit()
    assert promotions_view(db, tab="todos").rows[0].profit_cents == without + 300
    item = db.scalar(select(PromotionItem))
    item.status = "candidate"
    db.scalar(select(Promotion)).deadline_date = utcnow() - timedelta(hours=1)
    db.commit()
    assert promotions_view(db, tab="todos").rows == []


def test_simulacao_mostra_promocoes_ficticias(logged_client, db):
    from app.fake_data.seed import seed_demo
    seed_demo(db, rng_seed=1)
    db.commit()
    v = promotions_view(db, tab="todos", demo=True)
    assert v.counts["convites"] == 6 and v.counts["participando"] == 6
    assert all(r.margin_pct is not None for r in v.rows)
    html = logged_client.get("/precificacao/promocoes").text
    assert "Semana do Motociclista" in html and "Promoções do ML" in html
