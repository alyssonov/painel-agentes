"""Sugestões de layout aprovadas em 04/12/2026: dica no gráfico, anéis pelo ritmo, mais vendidos com
link e posição, filtro em "Por marketplace", cards de Pedidos, fotos dos anúncios, linha de
prejuízo, barra de dias de estoque, faixa das contas e o "carregando"."""

import re
import pytest

from app.core.images import safe_image_url
from app.core.timeutil import local_today, utcnow
from app.integrations.mercadolivre.mapping import listing_rows
from app.services import overview_extras as ox
from app.services.goal import BreakEven
from app.sync.shopee_listings import _image


@pytest.mark.parametrize("url, ok", [
    ("https://http2.mlstatic.com/D_NQ_123-I.jpg", True),
    ("http://http2.mlstatic.com/D_NQ_123-I.jpg", True),  # vira https
    ("https://down-br.img.susercontent.com/file/abc", True),
    ("https://cf.shopee.com.br/file/abc", True),
    ("https://evil.example.com/x.jpg", False),
    ("https://mlstatic.com.evil.com/x.jpg", False),
    ("javascript:alert(1)", False),
    (None, False),
])
def test_so_fotos_dos_servidores_dos_marketplaces(url, ok):
    got = safe_image_url(url)
    assert (got is not None) == ok
    if ok:
        assert got.startswith("https://")


def test_foto_do_anuncio_ml_e_shopee():
    row = listing_rows({"id": "MLB1", "title": "X", "price": 10, "status": "active",
                        "secure_thumbnail": "https://http2.mlstatic.com/a.jpg"})[0]
    assert row["thumbnail"] == "https://http2.mlstatic.com/a.jpg"
    assert listing_rows({"id": "MLB2", "title": "Y", "price": 10})[0]["thumbnail"] is None
    assert _image({"image": {"image_url_list": ["https://cf.shopee.com.br/file/a"]}}) == "https://cf.shopee.com.br/file/a"
    assert _image({}) is None


def test_csp_libera_so_as_fotos_dos_marketplaces(logged_client):
    csp = logged_client.get("/").headers["content-security-policy"]
    assert "img-src 'self' data: https://*.mlstatic.com" in csp and "script-src 'self';" in csp


def test_dica_do_grafico_tem_uma_faixa_por_dia(db, logged_client):
    c = ox.compare_chart(db, local_today(), utcnow(), "semana")
    assert len(c.points) == 7 and c.points[0][2] == "Segunda"
    assert c.points[-1][3] is None or local_today().weekday() == 6  # domingo ainda não chegou
    html = logged_client.get("/").text
    assert html.count('class="hour-hit"') == 7 and "data-hour-plot" in html


def test_mais_vendidos_com_link_e_posicao(db, logged_client):
    top = ox.top_products(db, local_today(), period="semana")
    assert top and all(t.moved is None or isinstance(t.moved, int) for t in top)
    html = logged_client.get("/").text.split('id="vendas"')[1]
    assert "rank-move" in html


def test_equilibrio_no_ritmo():
    # Dia 10 de um mês de 30 dias (faltam 21 contando hoje): 4.000 em 10 dias → 12.000 no mês.
    assert BreakEven(3_000_00, 10_000_00, 4_000_00, 30.0, 21, 10).on_track
    assert not BreakEven(3_000_00, 20_000_00, 4_000_00, 30.0, 21, 10).on_track
    assert BreakEven(3_000_00, 1_000_00, 4_000_00, 30.0, 21, 10).on_track  # já pagou


@pytest.mark.parametrize("period, label", [("dia", "hoje"), ("semana", "esta semana"), ("mes", "este mês")])
def test_por_marketplace_com_filtro(logged_client, period, label):
    html = logged_client.get(f"/?canais={period}").text
    box = html.split('id="marketplaces"')[1].split("</section>")[0]
    assert label in box and 'aria-pressed="true"' in box


def test_pedidos_com_despachar_hoje(logged_client):
    """Pedidos mostra "Despachar hoje" (18/12/2026) no lugar dos cards do período."""
    html = logged_client.get("/pedidos").text
    box = html.split('id="despachar-title"')[1].split("</section>")[0]
    for label in ("Despachar hoje", "Em aberto", "Embalado", "Enviado", "Com problema"):
        assert label in box
    assert "7 dias antes" not in html


def test_produtos_com_miniatura(logged_client):
    assert 'class="thumb"' in logged_client.get("/produtos").text


def test_lucro_real_destaca_prejuizo(logged_client):
    assert 'class="row-loss"' in logged_client.get("/margem").text  # a simulação tem um produto no prejuízo


def test_estoque_com_barra_de_dias(logged_client):
    html = logged_client.get("/estoque-precos").text
    assert 'class="days-bar' in html and "-1 dias" not in html and "-2 dias" not in html


def test_contas_conectadas_com_faixa(logged_client):
    html = logged_client.get("/integracoes").text
    assert "conn-banner" in html


def test_visao_geral_com_despachar_hoje_no_fim(logged_client):
    """Visão geral (18/12/2026): "Despachar hoje" igual à página Pedidos, no fim, depois do Faturamento."""
    from pathlib import Path
    html = logged_client.get("/").text
    css = Path("app/web/static/css/app.css").read_text(encoding="utf-8")
    order = lambda sel: int(re.search(re.escape(sel) + r" \{ order: (\d+)", css).group(1))
    assert order(".ov-grid #despachar") > order(".ov-grid #faturamento")
    box = html.split('id="despachar"')[1].split("</section>")[0]
    for label in ("Em aberto", "Embalado", "Enviado", "Com problema"):
        assert label in box
