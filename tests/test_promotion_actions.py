"""Entrar/sair de promoções do ML pelo painel: proposta, faixa de preço, aprovação e envio (API simulada)."""

import json
from datetime import timedelta

import httpx
import respx
from sqlalchemy import select

from app.config import get_settings
from app.core import actions
from app.core.db import utcnow
from app.models import Action, Promotion, PromotionItem
from app.models.enums import ActionStatus, ActionType, Channel
from tests.conftest import csrf_from
from tests.olist_helpers import connect_account
from tests.test_ml import connect_ml, ml_env  # noqa: F401 - fixture

SP = "https://api.mercadolibre.com/seller-promotions/items"


def _promo(db, kind="DEAL", status="candidate", **item):
    db.add(Promotion(channel=Channel.ML, external_id="P-1", type=kind, name="Natal", checked_at=utcnow(),
                     deadline_date=utcnow() + timedelta(days=3)))
    row = PromotionItem(promotion_id="P-1", item_id="MLB1", status=status, checked_at=utcnow(),
                        original_price_cents=10000, **item)
    db.add(row)
    db.commit()
    return row


def _proposal(db):
    return db.scalar(select(Action).where(Action.type == ActionType.PROMOTION, Action.status == ActionStatus.PENDING))


def test_propor_entrar_respeita_a_faixa_e_aprova_em_simulacao(logged_client, db):
    connect_account(db)
    item = _promo(db, suggested_cents=8500, min_cents=6000, max_cents=9000)
    page = logged_client.get("/precificacao/promocoes")
    assert "Propor entrar" in page.text and "o ML aceita de R$ 60,00 a R$ 90,00" in page.text
    token = csrf_from(page.text)
    r = logged_client.post(f"/precificacao/promocoes/{item.id}/propor", data={"csrf_token": token, "op": "entrar",
                                                                             "preco": "95,00"})
    assert "só aceita entre" in r.text and _proposal(db) is None
    r = logged_client.post(f"/precificacao/promocoes/{item.id}/propor", data={"csrf_token": token, "op": "entrar",
                                                                             "preco": "84,90"})
    action = _proposal(db)
    assert action.payload == {"op": "entrar", "item_id": "MLB1", "promotion_id": "P-1", "promotion_type": "DEAL",
                              "price_cents": 8490, "offer_id": None}
    assert "Aguardando aprovação" in r.text
    r = logged_client.post(f"/precificacao/promocoes/acao/{action.id}/aprovar", data={"csrf_token": token})
    assert "Modo simulação: nada foi alterado" in r.text
    db.refresh(action)
    assert action.status == ActionStatus.SIMULATED


@respx.mock
def test_entra_na_tradicional_e_sai_da_co_participacao_de_verdade(db, ml_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DRY_RUN", "false")
    get_settings.cache_clear()
    connect_ml(db)
    item = _promo(db)
    post = respx.post(f"{SP}/MLB1").mock(return_value=httpx.Response(201, json={"price": 84.9, "original_price": 100}))
    action = actions.propose(db, agent_slug=None, type=ActionType.PROMOTION, channel="ml", target_type="promocao",
                             target_id=item.id, payload={"op": "entrar", "item_id": "MLB1", "promotion_id": "P-1",
                                                         "promotion_type": "DEAL", "price_cents": 8490})
    actions.approve(db, action, actor="user:1")
    assert action.status == ActionStatus.EXECUTED, action.result
    assert json.loads(post.calls[0].request.content) == {"deal_price": 84.9, "promotion_id": "P-1",
                                                          "promotion_type": "DEAL"}
    assert post.calls[0].request.url.params["app_version"] == "v2"
    db.commit()
    db.expire_all()
    item = db.get(PromotionItem, item.id)
    assert (item.status, item.price_cents) == ("pending", 8490)
    # Preço fora da faixa: o ML recusa e a ação fica como falha, com texto simples.
    post.mock(return_value=httpx.Response(400, json={"message": "Errors: ERROR_CREDIBILITY_DISCOUNTED_PRICE"}))
    again = actions.propose(db, agent_slug=None, type=ActionType.PROMOTION, channel="ml", target_type="promocao",
                            target_id=item.id, payload={"op": "entrar", "item_id": "MLB1", "promotion_id": "P-1",
                                                        "promotion_type": "DEAL", "price_cents": 1000})
    actions.approve(db, again, actor="user:1")
    assert again.status == ActionStatus.FAILED and "faixa de desconto" in again.result
    # Co-participação: sair exige o offer_id.
    delete = respx.delete(f"{SP}/MLB2").mock(return_value=httpx.Response(200))
    leave = actions.propose(db, agent_slug=None, type=ActionType.PROMOTION, channel="ml", target_type="promocao",
                            target_id=1, payload={"op": "sair", "item_id": "MLB2", "promotion_id": "P-2",
                                                  "promotion_type": "MARKETPLACE_CAMPAIGN", "offer_id": "OF-9"})
    actions.approve(db, leave, actor="user:1")
    assert leave.status == ActionStatus.EXECUTED, leave.result
    params = delete.calls[0].request.url.params
    assert (params["promotion_type"], params["promotion_id"], params["offer_id"]) == ("MARKETPLACE_CAMPAIGN", "P-2", "OF-9")
    get_settings.cache_clear()


def test_co_participacao_entra_sem_preco_e_outros_tipos_nao(logged_client, db):
    connect_account(db)
    item = _promo(db, kind="MARKETPLACE_CAMPAIGN", meli_pct=5.0)
    page = logged_client.get("/precificacao/promocoes")
    assert "Desconto definido pela campanha; o Mercado Livre paga 5%" in page.text
    token = csrf_from(page.text)
    logged_client.post(f"/precificacao/promocoes/{item.id}/propor", data={"csrf_token": token, "op": "entrar"})
    assert _proposal(db).payload["price_cents"] is None
    db.scalar(select(Promotion).where(Promotion.external_id == "P-1")).type = "LIGHTNING"
    db.commit()
    r = logged_client.post(f"/precificacao/promocoes/{item.id}/propor", data={"csrf_token": token, "op": "entrar"})
    assert "ainda não altera" in r.text


@respx.mock
def test_desconto_individual_de_verdade(db, ml_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DRY_RUN", "false")
    get_settings.cache_clear()
    connect_ml(db)
    post = respx.post(f"{SP}/MLB5").mock(return_value=httpx.Response(201, json={"price": 70, "original_price": 100}))
    payload = {"op": "entrar", "promotion_type": "PRICE_DISCOUNT", "promotion_id": None, "item_id": "MLB5",
               "price_cents": 7090, "old_cents": 10000, "start": "2026-12-08", "finish": "2026-12-21"}
    action = actions.propose(db, agent_slug=None, type=ActionType.PROMOTION, channel="ml", target_type="anuncio",
                             target_id=5, payload=payload)
    actions.approve(db, action, actor="user:1")
    assert action.status == ActionStatus.EXECUTED and "até 21/12" in action.result, action.result
    assert json.loads(post.calls[0].request.content) == {
        "deal_price": 70.9, "start_date": "2026-12-08T00:00:00", "finish_date": "2026-12-21T00:00:00",
        "promotion_type": "PRICE_DISCOUNT"}
    assert post.calls[0].request.url.params["app_version"] == "v2"
    post.mock(return_value=httpx.Response(400, json={"error": "error_credibility_price",
                                                     "message": "The price is not credible."}))
    again = actions.propose(db, agent_slug=None, type=ActionType.PROMOTION, channel="ml", target_type="anuncio",
                            target_id=5, payload=payload)
    actions.approve(db, again, actor="user:1")
    assert again.status == ActionStatus.FAILED and "pequeno demais" in again.result
    get_settings.cache_clear()
