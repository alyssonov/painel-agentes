"""Impulsionador da Shopee: escolha dos anúncios, proposta, envio (API simulada) e página."""

import json
from datetime import timedelta

import httpx
import respx
from sqlalchemy import select

from app.agents.boost import candidates, plan_boost, run_boost_agent
from app.agents.registry import ensure_agents
from app.config import get_settings
from app.core import actions
from app.core.db import get_sessionmaker, utcnow
from app.integrations.tokens import TokenSet, store_tokens
from app.models import Action, Agent, IntegrationAccount, Listing
from app.models.enums import ActionStatus, ActionType, Channel, Provider
from tests.conftest import csrf_from
from tests.test_phase4 import product, sale
from tests.test_shopee_auth import shopee_env  # noqa: F401 - fixture

SP = "https://partner.shopeemobile.com/api/v2/product"
RULES = {"produtos_por_vez": 5, "dias_vendas": 30, "estoque_minimo": 1}


def _shopee(db):
    account = IntegrationAccount(provider=Provider.SHOPEE, account_name="Shopee", external_id="54804",
                                 is_demo=False, extra={})
    store_tokens(account, TokenSet(access_token="a", refresh_token="r", expires_in=14400))
    db.add(account)
    return account


def _listing(db, item_id, sku, sold, stock=10, status="active"):
    p = product(db, sku)
    db.add(Listing(channel=Channel.SHOPEE, external_id=item_id, item_id=item_id, sku=sku, product_id=p.id,
                   title=f"Peça {sku}", price_cents=5000, available_quantity=stock, status=status,
                   synced_at=utcnow()))
    for _ in range(sold):
        sale(db, p, channel=Channel.SHOPEE)
    return p


def test_escolhe_os_que_mais_vendem_com_estoque(db):
    _listing(db, "1", "A", sold=5)
    _listing(db, "2", "B", sold=9)
    _listing(db, "3", "C", sold=20, stock=0)  # sem estoque
    _listing(db, "4", "D", sold=7, status="paused")  # pausado
    _listing(db, "5", "E", sold=0)  # não vende
    db.commit()
    assert [c.item_id for c in candidates(db)] == ["2", "1"]
    assert [c.item_id for c in candidates(db, exclude={"2"})] == ["1"]


def test_proposta_respeita_vagas_e_nao_repete(db):
    ensure_agents(db)
    for i in range(6):
        _listing(db, str(i), f"S{i}", sold=i + 1)
    db.commit()
    boosted = [{"item_id": 5, "cool_down_second": 3000}, {"item_id": 4, "cool_down_second": 100}]
    action = plan_boost(db, boosted, RULES)
    db.commit()
    assert action.type == ActionType.BOOST_ITEMS and action.status == ActionStatus.PENDING
    assert action.payload["item_ids"] == ["3", "2", "1"]  # 3 vagas, sem os já impulsionados
    assert plan_boost(db, [], RULES) is None  # já há proposta esperando
    action.created_at = utcnow() - timedelta(hours=5)
    db.commit()
    novo = plan_boost(db, [], RULES)  # a antiga venceu: descarta e propõe de novo
    db.commit()
    assert action.status == ActionStatus.REJECTED and novo.payload["item_ids"] == ["5", "4", "3", "2", "1"]
    actions.reject(db, novo, actor="user:1")
    assert plan_boost(db, [{"item_id": i} for i in range(5)], RULES) is None  # sem vaga


@respx.mock
def test_aprovado_de_verdade_impulsiona_na_shopee(db, shopee_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DRY_RUN", "false")
    get_settings.cache_clear()
    _shopee(db)
    db.commit()
    route = respx.post(f"{SP}/boost_item").mock(return_value=httpx.Response(200, json={"error": "", "response": {
        "failure_list": [{"item_id": 2, "failed_reason": "can not boost item repeatedly"}],
        "success_list": {"item_id_list": [1]}}}))
    action = actions.propose(db, agent_slug="impulsionar", type=ActionType.BOOST_ITEMS, channel="shopee",
                             target_type="anuncios", target_id="shopee",
                             payload={"item_ids": ["1", "2"], "titles": ["A", "B"]})
    actions.approve(db, action, actor="user:1")
    assert action.status == ActionStatus.EXECUTED, action.result
    assert json.loads(route.calls[0].request.content) == {"item_id_list": [1, 2]}
    assert "1 anúncio(s) impulsionado(s)" in action.result and "can not boost" in action.result
    # Nenhum impulsionado = falha (fica para tentar de novo).
    route.mock(return_value=httpx.Response(200, json={"error": "", "response": {
        "failure_list": [{"item_id": 1, "failed_reason": "can not boost item repeatedly"}],
        "success_list": {"item_id_list": []}}}))
    other = actions.propose(db, agent_slug="impulsionar", type=ActionType.BOOST_ITEMS, channel="shopee",
                            target_type="anuncios", target_id="shopee", payload={"item_ids": ["1"], "titles": ["A"]})
    actions.approve(db, other, actor="user:1")
    assert other.status == ActionStatus.FAILED
    get_settings.cache_clear()


def test_simulacao_nao_envia(db):
    action = actions.propose(db, agent_slug="impulsionar", type=ActionType.BOOST_ITEMS, channel="shopee",
                             target_type="anuncios", target_id="shopee", payload={"item_ids": ["1"], "titles": ["A"]})
    actions.approve(db, action, actor="user:1")
    assert action.status == ActionStatus.SIMULATED


class FakeClient:
    def __init__(self, items):
        self.items = items

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def get_boosted_list(self):
        return self.items


def test_rodada_do_agente_le_e_propoe(db):
    ensure_agents(db)
    _shopee(db)
    _listing(db, "10", "X", sold=3)
    db.scalar(select(Agent).where(Agent.slug == "impulsionar")).enabled = True
    db.commit()
    run = run_boost_agent(get_sessionmaker(), client_factory=lambda: FakeClient([{"item_id": 99, "cool_down_second": 600}]))
    assert run.status == "ok" and "aguardando" in run.summary
    pend = db.scalar(select(Action).where(Action.type == ActionType.BOOST_ITEMS))
    assert pend.payload["item_ids"] == ["10"]


def test_pagina_aprovar_e_descartar(logged_client, db):
    ensure_agents(db)
    _listing(db, "10", "X", sold=3)
    action = actions.propose(db, agent_slug="impulsionar", type=ActionType.BOOST_ITEMS, channel="shopee",
                             target_type="anuncios", target_id="shopee",
                             payload={"item_ids": ["10"], "titles": ["Peça X"], "units": [3]}, reason="teste")
    db.commit()
    page = logged_client.get("/anuncios/impulsionar")
    assert page.status_code == 200 and "Peça X" in page.text and "Impulsionar estes" in page.text
    r = logged_client.post(f"/anuncios/impulsionar/{action.id}/aprovar",
                           data={"csrf_token": csrf_from(page.text)}, follow_redirects=True)
    assert "Modo simulação: nada foi enviado" in r.text
    db.refresh(action)
    assert action.status == ActionStatus.SIMULATED
