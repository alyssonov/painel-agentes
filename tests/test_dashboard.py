"""Visão geral com os dados de simulação."""

import pytest
from sqlalchemy import func, select

from app.fake_data.seed import SeedRefused, seed_demo
from app.models import IntegrationAccount, Order, Product
from app.models.enums import Channel, Provider
from app.services import dashboard


def test_visao_geral_mostra_simulacao(logged_client):
    html = logged_client.get("/").text
    assert "sim-chip" not in html  # etiqueta do topo removida (decisão do dono, 03/12/2026)
    for texto in ("Faturamento hoje", "Margem média hoje", "Pedidos hoje", "Ticket médio hoje",
                  "O que pede atenção", "Vendas da semana", "Mais vendidos"):
        assert texto in html
    # "Pedidos de hoje" saiu da Visão geral (pedido do dono, 15/12/2026); continua no modo TV.
    assert 'aria-labelledby="orders-title"' not in html
    assert "Agentes agora" not in html  # prévia de 04/12/2026 ("Faturamento do mês" voltou a pedido do dono)


def test_filtro_por_marketplace(logged_client):
    html = logged_client.get("/parciais/pedidos?canal=shopee").text
    assert "chip-shopee" in html
    assert "chip-ml" not in html
    html_ml = logged_client.get("/parciais/pedidos?canal=ml").text
    assert "chip-shopee" not in html_ml


def test_filtro_invalido_mostra_todos(db):
    seed_demo(db, rng_seed=1)
    todos = sum(len(c.orders) for c in dashboard.kanban(db))
    assert sum(len(c.orders) for c in dashboard.kanban(db, "xyz")) == todos


def test_todas_as_secoes_do_menu_funcionam(logged_client):
    for path in ("/", "/perguntas", "/anuncios", "/estoque-precos", "/pos-venda", "/margem", "/relatorios", "/agentes"):
        r = logged_client.get(path)
        assert r.status_code == 200, path
        assert "Chega na fase" not in r.text, path


def test_numeros_da_visao_geral(db):
    seed_demo(db, rng_seed=1)
    ov = dashboard.overview(db)
    assert ov.orders_today >= 6
    assert ov.revenue_today_cents > 0
    assert ov.avg_margin_pct is not None
    assert ov.loss_orders >= 1  # a simulação inclui uma venda com prejuízo
    assert ov.alerts[0].severity == "critico"  # urgentes primeiro
    from app.agents.registry import AGENTS
    assert len(ov.agents) == len(AGENTS)


def test_simulacao_e_idempotente(db):
    seed_demo(db, rng_seed=1)
    seed_demo(db, rng_seed=1)
    assert db.scalar(select(func.count()).select_from(Product)) == 18
    counts = db.execute(select(Order.channel, func.count()).group_by(Order.channel)).all()
    assert {c for c, _ in counts} == {Channel.ML, Channel.SHOPEE}


def test_simulacao_recusada_fora_do_dry_run(db, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("DRY_RUN", "false")
    get_settings.cache_clear()
    with pytest.raises(SeedRefused):
        seed_demo(db)
    get_settings.cache_clear()


def test_simulacao_recusada_com_conta_real(db):
    db.add(IntegrationAccount(provider=Provider.OLIST, account_name="Real", access_token_enc="abc"))
    db.commit()
    with pytest.raises(SeedRefused):
        seed_demo(db)


def test_simulacao_nao_apaga_dados_reais(db):
    db.add(Product(sku="REAL-1", name="Produto real", cost_cents=100, price_cents=200))
    db.commit()
    seed_demo(db, rng_seed=1)
    assert db.scalar(select(Product).where(Product.sku == "REAL-1")) is not None


def test_cards_de_hoje_sem_textos_extras(logged_client):
    """Os 4 cards de hoje só comparam com ontem; prejuízo fica em "O que pede atenção"."""
    html = logged_client.get("/").text
    hoje = html.split('id="hoje"')[1].split("</section>")[0]
    assert "com prejuízo" not in hoje and "taxa ainda não conferida" not in hoje
    assert "unidade vendida" not in hoje and "unidades vendidas" not in hoje
    assert hoje.count("ontem neste horário") + hoje.count("sem vendas ontem") + hoje.count("sem pedidos ontem") >= 4
    assert "prejuízo" in html.split('id="hoje"')[1]  # continua no "O que pede atenção"


def test_cartoes_do_quadro_enxutos(logged_client):
    """Cartão do quadro: marketplace, produto, valor e unidades; o motivo só em "Com problema"."""
    html = logged_client.get("/parciais/pedidos").text  # o quadro segue no modo TV e nesta parcial
    quadro = html.split('id="kanban"')[1]
    assert "unidade" in quadro and "Imprimir etiqueta<" not in quadro and "Venda com prejuízo" not in quadro
    for col in quadro.split('class="kcol kcol-')[1:]:
        if not col.startswith("problema"):
            assert "order-problem" not in col


def test_pedidos_de_hoje_sem_botao_de_imprimir_etiquetas(logged_client):
    """Pedido do dono (04/12/2026): o quadro da Visão geral não oferece imprimir etiquetas."""
    assert "/envios/etiquetas" not in logged_client.get("/").text


def test_atencao_antes_do_grafico_da_semana(logged_client):
    """Pedido do dono (04/12/2026): "O que pede atenção hoje" vem antes de "Vendas da semana"."""
    html = logged_client.get("/").text
    assert html.index('id="atencao"') < html.index('id="horas"') < html.index('id="mes"')
