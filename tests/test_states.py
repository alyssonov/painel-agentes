"""Vendas por estado (mapa em blocos e ranking) e leitura do estado no Olist."""

from datetime import timedelta

from app.core.db import utcnow
from app.integrations.olist.mapping import state_of
from app.models.enums import Channel
from app.services.brazil_map import LABELS, PATHS
from app.services.states import NAMES, states_view
from app.sync.olist_sync import sync_states
from tests.olist_helpers import connect_account
from tests.test_phase4 import product, sale


def test_estado_vem_da_entrega_ou_do_cliente():
    assert state_of({"enderecoEntrega": {"uf": "sp", "endereco": "Rua X"}}) == "SP"
    assert state_of({"enderecoEntrega": {}, "cliente": {"endereco": {"uf": "MG"}}}) == "MG"
    assert state_of({"cliente": {"nome": "A"}}) == "" and state_of({"enderecoEntrega": {"uf": "XX"}}) == ""


def test_mapa_tem_todos_os_estados_sem_sobrepor():
    assert set(PATHS) == set(NAMES) == set(LABELS) and len(PATHS) == 27


def test_ranking_e_estados_pendentes(logged_client, db):
    connect_account(db)
    p = product(db, "UF-1", price=10000)
    for uf, n in (("SP", 3), ("BA", 1), (None, 1)):
        for i in range(n):
            o = sale(db, p, channel=Channel.ML, hours_ago=i + 1 + (10 if uf == "BA" else 0) + (20 if uf is None else 0))
            o.state_uf = uf
    db.commit()
    v = states_view(db, utcnow() - timedelta(days=7), utcnow())
    assert [(r.uf, r.orders) for r in v.rows[:2]] == [("SP", 3), ("BA", 1)]
    assert v.unknown_orders == 1 and v.total_orders == 5 and round(v.rows[0].share) == 75
    sp = next(t for t in v.shapes if t[0].uf == "SP")[0]
    assert sp.level == 5 and next(t for t in v.shapes if t[0].uf == "BA")[0].level == 2
    assert v.regions[0][0] == "Sudeste"
    html = logged_client.get("/precificacao/impostos?periodo=7").text
    assert "Ranking dos estados" in html and "São Paulo" in html and "ainda sem estado" in html


class _FakeOlist:
    def __init__(self):
        self.calls = []

    def get_order(self, order_id):
        self.calls.append(order_id)
        return {"enderecoEntrega": {"uf": "PR"}}


def test_preenche_o_estado_dos_pedidos_antigos(db):
    p = product(db, "UF-2")
    o = sale(db, p, channel=Channel.SHOPEE)
    o.olist_id = "777"
    db.commit()
    fake = _FakeOlist()
    assert sync_states(db, fake, utcnow()) == 1 and fake.calls == ["777"]
    db.refresh(o)
    assert o.state_uf == "PR"
    assert sync_states(db, fake, utcnow()) == 0  # já lido: não consulta de novo


def test_pagina_na_simulacao(logged_client):
    html = logged_client.get("/precificacao/impostos").text
    assert "uf-map" in html and "Ranking dos estados" in html
