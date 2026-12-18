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
    assert c.mode == (mode if mode != "invalido" else "semana")
    assert c.today_path.startswith("M") and c.yesterday_path.startswith("M") and c.title
    assert c.today_total >= 0 and c.yesterday_total >= 0 and c.yesterday_same_time >= 0


def test_comparacao_do_dia_bate_com_o_card(db):
    from app.services.dashboard import overview
    c = ox.compare_chart(db, local_today(), utcnow(), "dia")
    assert c.yesterday_same_time == overview(db).revenue_yesterday_cents


def test_mais_vendidos(db):
    top = ox.top_products(db, local_today())
    assert len(top) <= 5 and all(a.units >= b.units for a, b in zip(top, top[1:]))
    # A barra é a parte do total do período: a soma de todos os produtos dá 100%.
    todos = ox.top_products(db, local_today(), limit=1000)
    if todos:
        assert abs(sum(t.pct for t in todos) - 100) < 1
        assert all(0 < t.pct <= 100 for t in todos)


def test_visao_geral_filtro_e_atencao_em_uma_linha(logged_client):
    html = logged_client.get("/?comparar=mes").text
    assert "Vendas do mês" in html and "Últimas vendas" not in html
    assert "quick-actions" not in html


def test_comparacao_em_unidades(db):
    c = ox.compare_chart(db, local_today(), utcnow(), "semana", "unidades")
    assert c.metric == "unidades" and c.title == "Vendas da semana"


def test_previsao_e_quanto_falta():
    c = ox.CompareChart(mode="dia", metric="valor", width=1, height=1, today_path="", yesterday_path="",
                        today_area="", now_x=0, now_y=0, labels=[], today_total=1000,
                        yesterday_same_time=2000, yesterday_total=8000)
    assert c.forecast == 4000 and c.match_gap == 7000 and c.match_pct == 12.5
    c.yesterday_same_time = 0
    assert c.forecast is None


def test_mais_vendidos_por_periodo_e_valor(db):
    today = local_today()
    por_valor = ox.top_products(db, today, period="mes", metric="valor")
    assert all(a.revenue >= b.revenue for a, b in zip(por_valor, por_valor[1:]))
    hoje = sum(t.units for t in ox.top_products(db, today, period="dia", limit=100))
    mes = sum(t.units for t in ox.top_products(db, today, period="mes", limit=100))
    assert hoje <= mes


def test_filtros_da_visao_geral_mantem_os_outros(logged_client):
    html = logged_client.get("/?comparar=mes&por=valor&mais=dia").text
    assert "Mais vendidos" in html and "Mais vendidos da semana" not in html
    # Trocar a medida do gráfico mantém o ranking como estava.
    assert "/?comparar=mes&amp;por=valor&amp;mais=dia&amp;medida=unidades" in html


def test_texto_quando_passa_do_periodo_anterior(logged_client):
    html = logged_client.get("/?comparar=semana").text
    assert "além de a " not in html and "além de o " not in html


def test_visao_geral_abre_na_semana(logged_client):
    html = logged_client.get("/").text
    # Em cima já tem o dia e embaixo o mês: o gráfico abre comparando a semana.
    assert "Vendas da semana" in html and "em relação à semana passada" in html
    assert 'class="hour-list"' in html and "Previsão" in html
    dia = logged_client.get("/?comparar=dia").text
    assert "Vendas de hoje" in dia and "em relação a ontem" in dia


def test_cards_de_hoje_pedidos_e_ticket(db, logged_client):
    from app.services.dashboard import overview
    ov = overview(db)
    if ov.orders_today:
        assert ov.ticket_today_cents == round(ov.revenue_today_cents / ov.orders_today)
    html = logged_client.get("/").text
    assert "Pedidos hoje" in html and "Ticket médio hoje" in html
    assert "Perguntas respondidas" not in html


def test_cards_de_hoje_mostram_ontem_neste_horario(db, logged_client):
    from app.services.dashboard import overview
    ov = overview(db)
    html = logged_client.get("/").text
    # O mesmo "ontem neste horário" do ticket médio nos outros cards (quando há base).
    esperado = 1 + bool(ov.revenue_yesterday_cents) + bool(ov.orders_yesterday) + (ov.margin_yesterday_pct is not None)
    assert html.count("ontem neste horário:") >= esperado - (0 if ov.ticket_yesterday_cents else 1)


def test_equilibrio_chega_em_quantos_dias():
    """Ponto de equilíbrio em barras (opção 3 do dono, 18/12/2026): "No ritmo atual, chega em X dias"."""
    from app.services.goal import BreakEven
    be = BreakEven(expenses=1, target=100_000, achieved=40_000, contribution_pct=10.0, days_left=12, day=20)
    assert be.days_to_reach == 30  # vende 2.000 por dia; faltam 60.000
    assert BreakEven(1, 100_000, 0, 10.0, 30, 1).days_to_reach is None  # sem vendas ainda
    assert BreakEven(1, 100_000, 120_000, 10.0, 5, 26).days_to_reach == 0  # já pagou
