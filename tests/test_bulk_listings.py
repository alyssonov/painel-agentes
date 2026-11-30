"""Ações em massa nos anúncios: propostas, aprovação pelo gateway e escrita só depois de aprovar."""

import json

import httpx
import respx
from sqlalchemy import select

from app.config import get_settings
from app.core import actions
from app.core.db import utcnow
from app.integrations.tokens import TokenSet, store_tokens
from app.models import Action, IntegrationAccount, Listing, ListingCompat, Product
from app.models.enums import ActionStatus, ActionType, Provider
from app.services.bulk_listings import find, propose, take_ai_queue
from app.services.store_settings import get_setting
from tests.conftest import csrf_from
from tests.test_shopee_auth import shopee_env  # noqa: F401 - fixture

SP = "https://partner.shopeemobile.com/api/v2/product"


def _listing(db, channel, item, title="Peça", price=10000, status="active", sku=None, product_id=None):
    row = Listing(channel=channel, external_id=item, item_id=item, title=title, price_cents=price, status=status,
                  sku=sku, product_id=product_id, synced_at=utcnow())
    db.add(row)
    db.flush()
    return row


def test_busca_um_por_anuncio_e_propostas(db):
    a = _listing(db, "ml", "MLB1", "Pastilha CG")
    db.add(Listing(channel="ml", external_id="MLB1-v2", item_id="MLB1", title="Pastilha CG", price_cents=1,
                   status="active", synced_at=utcnow()))  # variação do mesmo anúncio
    b = _listing(db, "shopee", "777", "Capa de chuva", status="paused")
    db.add(ListingCompat(channel="ml", item_id="MLB1", total=0, brands=[], vehicles=[], pending=True))
    db.commit()
    assert [r.listing.item_id for r in find(db)] == ["777", "MLB1"]  # título em ordem; sem repetir a variação
    r = propose(db, "pausar", [a.id, b.id])
    assert r.created == 1 and "já está pausado" in r.skipped[0]
    r = propose(db, "compat_aceitar", [a.id, b.id])
    assert r.created == 1  # só o do ML com sugestões
    r = propose(db, "preco_reajuste", [a.id], value=10)
    assert r.created == 0 and "Precificação" in r.skipped[0]  # preço do ML tem a sua tela
    db.commit()
    types = sorted(x.type for x in db.scalars(select(Action)))
    assert types == [ActionType.LISTING_COMPAT, ActionType.LISTING_STATUS]


def test_preco_da_shopee_pela_margem_e_simulacao(db):
    p = Product(sku="CAPA-1", name="Capa", cost_cents=3000)
    db.add(p)
    db.flush()
    s = _listing(db, "shopee", "777", price=5000, product_id=p.id)
    db.commit()
    r = propose(db, "preco_margem", [s.id], value=20, ending_90=False)
    assert r.created == 1
    action = db.scalar(select(Action))
    # (custo 30) / (1 − 25% estimado da Shopee − 20% margem) = 54,55
    assert action.payload["price_cents"] == 5455 and action.channel == "shopee"
    actions.approve(db, action, actor="user:1")  # modo simulação: nada sai
    assert action.status == ActionStatus.SIMULATED


def test_texto_com_ia_vai_para_a_fila_do_agente(db):
    a = _listing(db, "ml", "MLB9", "Retentor")
    s = _listing(db, "shopee", "888")
    db.commit()
    r = propose(db, "texto_ia", [a.id, s.id])
    assert r.created == 2 and get_setting(db, "fila_anuncios_ia") == ["MLB9"]
    assert get_setting(db, "fila_anuncios_ia_shopee") == [s.id]
    taken = take_ai_queue(db, 5)
    assert [q.item_id for q in taken] == ["MLB9"] and get_setting(db, "fila_anuncios_ia") == []


@respx.mock
def test_aprovado_de_verdade_pausa_na_shopee_e_copia_veiculos(db, shopee_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DRY_RUN", "false")
    get_settings.cache_clear()
    account = IntegrationAccount(provider=Provider.SHOPEE, account_name="Shopee", external_id="54804", extra={})
    store_tokens(account, TokenSet(access_token="a", refresh_token="r", expires_in=14400))
    db.add(account)
    alvo, modelo = _listing(db, "shopee", "777"), _listing(db, "shopee", "555")
    db.add(ListingCompat(channel="shopee", item_id="777", total=1, brands=[], vehicles=[],
                         vehicle_ids=[{"brand_id": 1, "model_id": 2}]))
    db.add(ListingCompat(channel="shopee", item_id="555", total=2, brands=[], vehicles=[],
                         vehicle_ids=[{"brand_id": 1, "model_id": 2}, {"brand_id": 3, "model_id": 4, "year_id": 5}]))
    db.commit()
    unlist = respx.post(f"{SP}/unlist_item").mock(return_value=httpx.Response(200, json={
        "error": "", "response": {"failure_list": [], "success_list": [{"item_id": 777, "unlist": True}]}}))
    update = respx.post(f"{SP}/update_item").mock(return_value=httpx.Response(200, json={"error": "", "response": {}}))
    propose(db, "pausar", [alvo.id])
    propose(db, "compat_copiar", [alvo.id, modelo.id], from_item_id="555")
    db.commit()
    for action in db.scalars(select(Action)).all():
        actions.approve(db, action, actor="user:1")
        assert action.status == ActionStatus.EXECUTED, action.result
    assert json.loads(unlist.calls[0].request.content) == {"item_list": [{"item_id": 777, "unlist": True}]}
    sent = json.loads(update.calls[0].request.content)["compatibility_info"]["vehicle_info_list"]
    assert sent == [{"brand_id": 1, "model_id": 2}, {"brand_id": 3, "model_id": 4, "year_id": 5}]  # atual + novos
    assert db.get(Listing, alvo.id).status == "paused"
    get_settings.cache_clear()


def test_tela_e_permissao(logged_client, db):
    a = _listing(db, "ml", "MLB1", "Pastilha CG")
    db.commit()
    page = logged_client.get("/anuncios/massa?ver=1")
    assert page.status_code == 200 and "Pastilha CG" in page.text
    r = logged_client.post("/anuncios/massa/propor", data={"csrf_token": csrf_from(page.text), "acao": "pausar",
                                                            "anuncio": str(a.id)}, follow_redirects=False)
    assert r.status_code == 303
    assert db.scalar(select(Action).where(Action.type == ActionType.LISTING_STATUS, Action.target_id == str(a.id)))


@respx.mock
def test_texto_aprovado_vai_para_a_shopee(db, shopee_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DRY_RUN", "false")
    get_settings.cache_clear()
    account = IntegrationAccount(provider=Provider.SHOPEE, account_name="Shopee", external_id="54804", extra={})
    store_tokens(account, TokenSet(access_token="a", refresh_token="r", expires_in=14400))
    db.add(account)
    s = _listing(db, "shopee", "777")
    db.commit()
    route = respx.post(f"{SP}/update_item").mock(return_value=httpx.Response(200, json={"error": "", "response": {}}))
    action = actions.propose(db, agent_slug="anuncios", type=ActionType.UPDATE_LISTING, channel="shopee",
                             target_type="anuncio", target_id=s.id,
                             payload={"item_id": "777", "title": "Capa Delta", "description": "Texto novo"})
    actions.approve(db, action, actor="user:1")
    assert action.status == ActionStatus.EXECUTED, action.result
    assert json.loads(route.calls[0].request.content) == {"item_id": 777, "description": "Texto novo",
                                                           "item_name": "Capa Delta"}
    get_settings.cache_clear()


def test_preco_de_variacao_da_shopee_leva_o_model_id(db):
    v = Listing(channel="shopee", external_id="900-11", item_id="900", title="Capa", variation_label="P",
                price_cents=5990, status="active", synced_at=utcnow())
    db.add(v)
    db.commit()
    assert propose(db, "preco_reajuste", [v.id], value=10, ending_90=False).created == 1
    action = db.scalar(select(Action).where(Action.type == ActionType.UPDATE_PRICE))
    assert action.payload["model_id"] == "11" and action.payload["price_cents"] == 6589
    assert action.payload["title"] == "Capa (P)"
