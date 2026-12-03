"""Concorrentes de olho: link → anúncio, leitura (API simulada), aviso de baixa e página."""

from datetime import timedelta

import httpx
import respx
from sqlalchemy import select

from app.core.db import get_sessionmaker, utcnow
from app.integrations.mercadolivre.auth import MLTokenProvider
from app.integrations.mercadolivre.client import MLClient
from app.models import Alert, CompetitorWatch, Listing
from app.models.enums import AlertSeverity, Channel
from app.services.competitors import competitors_view
from app.sync.ml_competitors import parse_item_id, sync_competitors
from tests.conftest import csrf_from
from tests.test_ml import connect_ml, ml_env  # noqa: F401 - fixture
from tests.test_phase4 import product

API = "https://api.mercadolibre.com"


def test_reconhece_o_link_do_anuncio():
    assert parse_item_id("https://produto.mercadolivre.com.br/MLB-1234567890-retrovisor-cg-_JM") == "MLB1234567890"
    assert parse_item_id("mlb987654321") == "MLB987654321"
    assert parse_item_id("https://www.mercadolivre.com.br/retrovisor/p/MLB19876543") is None  # catálogo
    assert parse_item_id("qualquer coisa") is None


@respx.mock
def test_le_o_concorrente_e_avisa_quando_baixa(db, ml_env):  # noqa: F811
    account = connect_ml(db)
    p = product(db, "RET-1", cost=3000, price=10000)
    db.add(Listing(channel=Channel.ML, external_id="MLB1", item_id="MLB1", sku="RET-1", product_id=p.id,
                   title="Retrovisor", price_cents=10000, status="active", synced_at=utcnow()))
    db.add(CompetitorWatch(item_id="MLB555", product_id=p.id))
    db.commit()
    price = {"v": 105.0}
    route = respx.get(f"{API}/items/MLB555").mock(side_effect=lambda r: httpx.Response(200, json={
        "id": "MLB555", "title": "Retrovisor CG outra loja", "price": price["v"], "original_price": 120,
        "status": "active", "seller_id": 9, "permalink": "https://produto.mercadolivre.com.br/MLB-555",
        "available_quantity": 7, "shipping": {"free_shipping": True, "logistic_type": "fulfillment"}}))
    client = MLClient(MLTokenProvider(get_sessionmaker()), sleep=lambda _s: None)
    now = utcnow()
    assert sync_competitors(db, client, account, "123", now) == 1
    w = db.scalar(select(CompetitorWatch))
    assert (w.price_cents, w.original_price_cents, w.full, w.free_shipping) == (10500, 12000, True, True)
    assert route.calls.last.request.method == "GET"
    # Dentro das 3 horas não lê de novo; depois, lê e vê a baixa de preço.
    assert sync_competitors(db, client, account, "123", now + timedelta(hours=1)) == 0
    price["v"] = 95.0
    assert sync_competitors(db, client, account, "123", now + timedelta(hours=4)) == 1
    w = db.scalar(select(CompetitorWatch))
    assert (w.previous_price_cents, w.price_cents) == (10500, 9500)
    alert = db.scalar(select(Alert).where(Alert.source == "concorrentes"))
    assert alert and "baixou" in alert.title and alert.severity == AlertSeverity.WARNING
    row = competitors_view(db).rows[0]
    assert row.verdict == "mais_caro" and row.diff_cents == 500 and row.margin_at_their_price is not None


def test_pagina_adicionar_e_remover(logged_client, db):
    from tests.olist_helpers import connect_account

    connect_account(db)
    product(db, "RET-2", price=10000)
    db.commit()
    page = logged_client.get("/precificacao/concorrentes")
    assert page.status_code == 200 and "Acompanhar um concorrente" in page.text
    token = csrf_from(page.text)
    logged_client.post("/precificacao/concorrentes", data={
        "csrf_token": token, "link": "https://produto.mercadolivre.com.br/MLB-4444444-x", "sku": "RET-2"})
    w = db.scalar(select(CompetitorWatch).where(CompetitorWatch.is_demo.is_(False)))
    assert w.item_id == "MLB4444444" and w.product_id is not None and not w.is_demo
    r = logged_client.post("/precificacao/concorrentes", data={"csrf_token": token, "link": "nada"})
    assert "Não reconheci" in r.text
    logged_client.post(f"/precificacao/concorrentes/{w.id}/remover", data={"csrf_token": token})
    db.expire_all()
    assert db.scalar(select(CompetitorWatch).where(CompetitorWatch.is_demo.is_(False))) is None


def test_simulacao_mostra_concorrentes(logged_client, db):
    from app.fake_data.seed import seed_demo

    seed_demo(db, rng_seed=1)
    html = logged_client.get("/precificacao/concorrentes").text
    assert "outra loja" in html and "Você está mais" in html
