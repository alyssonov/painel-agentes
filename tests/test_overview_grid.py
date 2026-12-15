"""Visão geral em grade e botão de cada aviso (pedidos do dono, 15/12/2026)."""


def test_acao_de_cada_aviso_leva_a_uma_pagina_do_painel():
    from app.services.overview_extras import alert_action

    assert alert_action("posvenda") == ("/pos-venda", "Responder")
    assert alert_action("despacho")[0] == "/pedidos"
    assert alert_action("ml") == ("/integracoes", "Ver conta")
    assert alert_action("desconhecido") is None
    assert alert_action(None) is None


def test_meta_e_ponto_de_equilibrio_no_mesmo_quadro(logged_client):
    html = logged_client.get("/").text
    assert 'class="ov-grid"' in html
    i = html.index('id="meta"')
    assert "goal-combo" in html[i - 80:i]
    assert html.count('class="card goal-pane') == 1


def test_por_marketplace_em_unidades(logged_client):
    html = logged_client.get("/?canais_por=unidades").text
    i = html.index('id="marketplaces"')
    bloco = html[i:html.index("</section>", i)]
    assert 'aria-label="Medida"' in bloco and "das unidades" in bloco or "Nenhuma venda" in bloco
    assert "do faturamento" in logged_client.get("/").text or "Nenhuma venda" in logged_client.get("/").text
