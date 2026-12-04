"""Blocos extras da Visão geral: atalhos, hoje × ontem, mais vendidos, últimas vendas, anel da meta."""

from datetime import date

from app.core.timeutil import local_today, utcnow
from app.services import overview_extras as ox


def test_today_label():
    assert ox.today_label(date(2026, 12, 4)) == "Sexta, 4 de dezembro"


def test_goal_ring_limita_entre_0_e_100():
    assert ox.GoalRing(150).dash == ox.GoalRing(100).circumference
    assert ox.GoalRing(-5).dash == 0
    assert ox.GoalRing(50).dash == round(ox.GoalRing(50).circumference / 2, 1)


def test_atalhos_com_numeros(db):
    quick = ox.quick_actions(db, to_ship=7)
    ship = next(q for q in quick if q.href.startswith("/pedidos?"))
    assert ship.count == 7 and ship.urgent
    assert any(q.count is None for q in quick)  # atalhos simples (lista de separação etc.)


def test_grafico_hora_a_hora_e_listas(db):
    today = local_today()
    h = ox.hour_chart(db, today, utcnow())
    assert h.today_path.startswith("M") and h.yesterday_path.startswith("M")
    assert h.today_total >= 0 and h.yesterday_total >= h.yesterday_same_time >= 0
    top = ox.top_products(db, today)
    assert len(top) <= 5 and all(a.units >= b.units for a, b in zip(top, top[1:]))
    if top:
        assert top[0].pct == 100
    assert len(ox.latest_sales(db, today)) <= 5


def test_visao_geral_limita_quadro_de_pedidos(logged_client):
    html = logged_client.get("/").text
    # Cada coluna mostra no máximo 3 pedidos; o resto vira "+ N pedido(s)".
    assert html.count('class="kcol-more') == html.count("kcol-more")
