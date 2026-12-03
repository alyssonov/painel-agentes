"""Publicidade: "O que fazer agora" em cada anúncio patrocinado."""

from app.models import AdGroup
from app.services.ads import advise


def _g(**kw):
    base = dict(ad_group_id="1", title="Anúncio", cost_cents=0, revenue_cents=0, clicks=0, prints=0, sales=0)
    base.update(kw)
    return AdGroup(**base)


def test_gastando_sem_venda_e_sem_estoque():
    a = advise(_g(cost_cents=5000, clicks=30), margin_pct=None, stock=0)
    assert a.keys == ["sem_estoque", "sem_venda"] and a.needs_action


def test_prejuizo_pede_revisar_preco():
    a = advise(_g(cost_cents=2000, revenue_cents=20000, sales=2, clicks=20), margin_pct=-3.0, stock=5)
    assert "revisar_preco" in a.keys


def test_muito_clique_pouca_venda_e_pouca_atencao():
    a = advise(_g(cost_cents=2000, revenue_cents=9000, sales=1, clicks=200), margin_pct=12.0, stock=3)
    assert a.keys == ["melhorar_anuncio"] and "clica" in a.tips[0]
    b = advise(_g(cost_cents=500, revenue_cents=4000, sales=1, clicks=4, prints=4000), margin_pct=12.0, stock=3)
    assert b.keys == ["melhorar_anuncio"] and "foto principal" in b.tips[0]


def test_bom_retorno_pode_investir_mais():
    a = advise(_g(cost_cents=1000, revenue_cents=20000, sales=6, clicks=60), margin_pct=15.0, stock=10)
    assert a.keys == ["investir_mais"] and not a.needs_action
    assert advise(_g(cost_cents=1000, revenue_cents=4000, sales=2, clicks=30), 15.0, 10).keys == []
