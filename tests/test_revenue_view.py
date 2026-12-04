"""Quadro Faturamento da Visão geral com filtros: 30/60/90 dias, mês escolhido e comparação."""

from datetime import date, timedelta

import pytest

from app.core.timeutil import local_today
from app.services.charts import DayPoint, bar_chart
from app.services.revenue_view import _parse_month, month_options, revenue_view


@pytest.mark.parametrize("mode, days", [("30", 30), ("60", 60), ("90", 90), ("x", 30)])
def test_ultimos_dias(db, mode, days):
    v = revenue_view(db, 0, demo=True, mode=mode)
    assert len(v.chart.bars) == days and f"últimos {days} dias" in v.title


def test_mes_escolhido_e_comparacao(db):
    today = local_today()
    this = f"{today:%Y-%m}"
    prev = f"{today.replace(day=1) - timedelta(days=1):%Y-%m}"
    v = revenue_view(db, 0, demo=True, mode="mes", month=this, compare=prev)
    assert v.month == this and v.compare == prev and " dia 1: R$" in v.chart.bars[0].tip
    # barras do mês escolhido só até hoje; os dias seguintes têm só a dica do mês comparado
    last_prev = (today.replace(day=1) - timedelta(days=1)).day
    assert len(v.chart.bars) == max(today.day, last_prev)
    assert all(b.path == "" for b in v.chart.bars[today.day:])
    assert v.compare_note == f"até o dia {today.day}" or today.day == 31
    sem = revenue_view(db, 0, demo=True, mode="mes", month=this, compare=this)  # mesmo mês: sem comparação
    assert sem.compare == "" and sem.compare_total is None


def test_mes_invalido_ou_futuro_vira_o_atual(db):
    today = local_today()
    assert revenue_view(db, 0, demo=True, mode="mes", month="abc").month == f"{today:%Y-%m}"
    assert revenue_view(db, 0, demo=True, mode="mes", month=f"{today.year + 1}-01").month == f"{today:%Y-%m}"
    assert _parse_month("2026-13") is None and _parse_month("2026-02") == date(2026, 2, 1)


def test_lista_de_meses(db):
    opts = month_options(db)
    assert opts[0][0] == f"{local_today():%Y-%m}" and len(opts) <= 24


def test_linha_de_comparacao_na_dica():
    pts = [DayPoint(date(2026, 12, d), revenue=100_00 * d) for d in (1, 2)]
    other = [DayPoint(date(2026, 11, d), revenue=50_00) for d in (1, 2, 3)]
    c = bar_chart(pts, "revenue", compare=other, compare_label="nov", day_labels=True, slots=31)
    assert "nov dia 1: R$ 50,00" in c.bars[0].tip and [x.label for x in c.xlabels][-1] == "31"
    # barras lado a lado: 3 barras do outro mês; o dia 3 (ainda sem venda) tem só a dica de novembro
    assert len(c.compare_bars) == 3 and c.bars[2].path == "" and c.bars[2].tip == "nov dia 3: R$ 50,00"


def test_visao_geral_com_filtros(logged_client):
    html = logged_client.get("/?fat=mes").text
    box = html.split('id="faturamento"')[1].split("</section>")[0]
    assert "Comparar com" in box and 'name="fat_mes"' in box
    assert "últimos 90 dias" in logged_client.get("/?fat=90").text


def test_faturamento_do_mes_nos_cards(logged_client):
    box = logged_client.get("/").text.split('id="mes"')[1].split("</section>")[0]
    assert "Faturamento do mês" in box and "Lucro real do mês" in box


def test_quadro_com_tamanho_fixo(logged_client):
    # a linha de filtros e as 2 linhas do resumo aparecem em todos os modos (altura fixa)
    for url in ("/?fat=30", "/?fat=mes"):
        box = logged_client.get(url).text.split('id="faturamento"')[1].split("</section>")[0]
        assert 'name="fat_mes"' in box and 'class="rev-sub"' in box
    assert "média de R$" in logged_client.get("/?fat=30").text


def test_cards_do_mes_com_faixa(logged_client):
    box = logged_client.get("/").text.split('id="mes"')[1].split("</section>")[0]
    assert box.count("tone-") >= 4
