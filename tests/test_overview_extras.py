"""Blocos extras da Visão geral: comparação dia/semana/mês, mais vendidos e anel da meta."""

import pytest

from app.core.timeutil import local_today, utcnow
from app.services import overview_extras as ox


def test_goal_ring_limita_entre_0_e_100():
    assert ox.GoalRing(150).dash == ox.GoalRing(100).circumference
    assert ox.GoalRing(-5).dash == 0
    assert ox.GoalRing(50).dash == round(ox.GoalRing(50).circumference / 2, 1)


@pytest.mark.parametrize("mode", ["dia", "semana", "mes", "invalido"])
def test_comparacao_por_periodo(db, mode):
    c = ox.compare_chart(db, local_today(), utcnow(), mode)
    assert c.mode == (mode if mode != "invalido" else "dia")
    assert c.today_path.startswith("M") and c.yesterday_path.startswith("M") and c.title
    assert c.today_total >= 0 and c.yesterday_total >= 0 and c.yesterday_same_time >= 0


def test_comparacao_do_dia_bate_com_o_card(db):
    from app.services.dashboard import overview
    c = ox.compare_chart(db, local_today(), utcnow(), "dia")
    assert c.yesterday_same_time == overview(db).revenue_yesterday_cents


def test_mais_vendidos(db):
    top = ox.top_products(db, local_today())
    assert len(top) <= 5 and all(a.units >= b.units for a, b in zip(top, top[1:]))
    if top:
        assert top[0].pct == 100


def test_visao_geral_filtro_e_atencao_em_uma_linha(logged_client):
    html = logged_client.get("/?comparar=mes").text
    assert "Vendas deste mês × mês passado" in html and "Últimas vendas" not in html
    assert "quick-actions" not in html
