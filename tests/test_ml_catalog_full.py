"""Catálogo (price_to_win), estoque no Full e tendências do ML: leitura (API simulada), avisos e páginas."""

from datetime import timedelta

import httpx
import respx
from sqlalchemy import select

from app.core.db import get_sessionmaker, utcnow
from app.integrations.mercadolivre.auth import MLTokenProvider
from app.integrations.mercadolivre.client import MLClient
from app.integrations.mercadolivre.mapping import listing_rows
from app.models import Action, Alert, CatalogCompetition, FullStock, Listing
from app.models.enums import ActionStatus, ActionType, AlertSeverity, Channel
from app.services.catalog import catalog_view
from app.services.full_stock import full_view
from app.services.trends import trends_view
from app.sync.ml_catalog import sync_catalog, sync_full_stock, sync_trends
from tests.conftest import csrf_from
from tests.test_ml import connect_ml, ml_env  # noqa: F401 - fixture
from tests.test_phase4 import product, sale
from tests.test_prices import ref

API = "https://api.mercadolibre.com"


def _client():
    return MLClient(MLTokenProvider(get_sessionmaker()), sleep=lambda _s: None)


def _listing(db, item_id, sku, **kw):
    p = product(db, sku, cost=3000, price=10000)
    li = Listing(channel=Channel.ML, external_id=item_id, item_id=item_id, sku=sku, product_id=p.id,
                 title=f"Peça {sku}", price_cents=10000, status="active", synced_at=utcnow(), **kw)
    db.add(li)
    return p, li


def test_mapeia_catalogo_inventario_e_categoria():
    item = {"id": "MLB1", "title": "X", "price": 10, "status": "active", "catalog_listing": True,
            "inventory_id": "ABC1", "category_id": "MLB1747", "shipping": {"logistic_type": "fulfillment"},
            "variations": [{"id": 7, "price": 10, "available_quantity": 2, "inventory_id": "VAR7",
                            "attribute_combinations": [{"value_name": "Preto"}]}]}
    row = listing_rows(item)[0]
    assert (row["catalog_listing"], row["inventory_id"], row["category_id"]) == (True, "VAR7", "MLB1747")


@respx.mock
def test_le_o_catalogo_e_avisa_quando_perde(db, ml_env):  # noqa: F811
    account = connect_ml(db)
    _listing(db, "MLB1", "A", catalog_listing=True)
    db.commit()
    state = {"status": "winning"}
    route = respx.get(f"{API}/items/MLB1/price_to_win").mock(side_effect=lambda r: httpx.Response(200, json={
        "item_id": "MLB1", "current_price": 100, "currency_id": "BRL",
        "price_to_win": 94.5 if state["status"] == "competing" else None, "status": state["status"],
        "visit_share": "minimum", "competitors_sharing_first_place": 0, "catalog_product_id": "MLB999",
        "reason": ["winner_has_better_reputation"],
        "boosts": [{"id": "fulfillment", "status": "opportunity"}, {"id": "free_shipping", "status": "boosted"}],
        "winner": {"item_id": "MLB2", "price": 94.5}}))
    now = utcnow()
    assert sync_catalog(db, _client(), account, "123", now) == 1
    assert route.calls.last.request.url.params["version"] == "v2"
    assert sync_catalog(db, _client(), account, "123", now + timedelta(hours=1)) == 0  # dentro das 3 h
    state["status"] = "competing"
    assert sync_catalog(db, _client(), account, "123", now + timedelta(hours=4)) == 1
    c = db.scalar(select(CatalogCompetition))
    assert (c.status, c.previous_status, c.price_to_win_cents, c.winner_price_cents) == ("competing", "winning", 9450, 9450)
    alert = db.scalar(select(Alert).where(Alert.source == "catalogo"))
    assert alert.severity == AlertSeverity.WARNING and "Perdeu o catálogo" in alert.title and "94,50" in alert.detail
    row = catalog_view(db).rows[0]
    assert row.opportunities == ["Full"] and row.has == ["Frete grátis"] and row.margin_to_win is not None


def test_propor_preco_para_ganhar_vira_acao(logged_client, db):
    _listing(db, "MLB1", "A", catalog_listing=True)
    r = ref(item_id="MLB1")
    db.add(r)
    db.add(CatalogCompetition(item_id="MLB1", title="Peça A", status="competing", price_cents=10000,
                              price_to_win_cents=9450, reasons=[], boosts=[], checked_at=utcnow()))
    db.commit()
    from tests.olist_helpers import connect_account
    connect_account(db)
    page = logged_client.get("/precificacao/catalogo")
    assert page.status_code == 200 and "Propor R$ 94,50" in page.text
    c = db.scalar(select(CatalogCompetition).where(CatalogCompetition.is_demo.is_(False)))
    resp = logged_client.post(f"/precificacao/catalogo/{c.id}/propor", data={"csrf_token": csrf_from(page.text)})
    assert "Proposta criada" in resp.text, resp.text[resp.text.find("flash flash"):][:300]
    action = db.scalar(select(Action).where(Action.type == ActionType.UPDATE_PRICE, Action.topic == "catalogo"))
    assert action.status == ActionStatus.PENDING and action.payload["price_cents"] == 9450
    assert action.target_id == str(r.id)


@respx.mock
def test_le_o_full_e_avisa_quando_acaba(db, ml_env):  # noqa: F811
    account = connect_ml(db)
    p, _ = _listing(db, "MLB5", "F", fulfillment=True, inventory_id="LCQI1")
    for _ in range(30):
        sale(db, p, channel=Channel.ML)  # 1 por dia
    db.commit()
    stock = {"available": 5}
    respx.get(f"{API}/inventories/LCQI1/stock/fulfillment").mock(side_effect=lambda r: httpx.Response(200, json={
        "inventory_id": "LCQI1", "total": stock["available"] + 3, "available_quantity": stock["available"],
        "not_available_quantity": 3, "not_available_detail": [
            {"status": "damaged", "quantity": 2, "conditions": [{"condition": "arrived_damaged", "quantity": 2}]},
            {"status": "noFiscalCoverage", "quantity": 1}],
        "external_references": [{"type": "item", "id": "MLB5", "variation_id": None}]}))
    now = utcnow()
    assert sync_full_stock(db, _client(), account, "123", now) == 1
    row = full_view(db).rows[0]
    assert row.situation == ("Mandar mais", "atencao") and round(row.days_left) == 5
    assert row.blocked == ["2 danificado (2 chegou danificado)", "1 sem cobertura fiscal (nota)"]
    assert db.scalar(select(Alert).where(Alert.source == "full")).severity == AlertSeverity.WARNING
    stock["available"] = 0
    sync_full_stock(db, _client(), account, "123", now + timedelta(hours=2))
    alert = db.scalar(select(Alert).where(Alert.source == "full", Alert.status == "aberto"))
    assert alert.severity == AlertSeverity.CRITICAL and "Acabou no Full" in alert.title
    assert db.scalar(select(FullStock)).available == 0


@respx.mock
def test_tendencias_marca_o_que_a_loja_tem(db, ml_env):  # noqa: F811
    account = connect_ml(db)
    _listing(db, "MLB1", "R", category_id="MLB1747")
    db.scalar(select(Listing)).title = "Retrovisor Fan 160 Par Cromado"
    db.commit()
    respx.get(f"{API}/trends/MLB").mock(return_value=httpx.Response(200, json=[
        {"keyword": "capacete fechado", "url": "u"}]))
    respx.get(f"{API}/trends/MLB/MLB1747").mock(return_value=httpx.Response(200, json=[
        {"keyword": "retrovisor fan 160", "url": "u"}, {"keyword": "retrovisor xre", "url": "u"}]))
    assert sync_trends(db, _client(), account, "123", utcnow()) == 3
    view = trends_view(db)
    cat, general = view.blocks
    assert [bool(w.listings) for w in cat.words] == [True, False] and cat.missing == 1
    assert general.words[0].keyword == "capacete fechado" and general.words[0].group == "Crescendo mais"


def test_paginas_abrem(logged_client):
    for url in ("/precificacao/catalogo", "/estoque-precos/full", "/anuncios/tendencias"):
        assert logged_client.get(url).status_code == 200, url
