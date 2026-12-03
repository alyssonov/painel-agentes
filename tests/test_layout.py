"""Layout simplificado e dinâmico (pacotes A, B e C de 03/12/2026)."""


def test_visao_geral_resumida(logged_client):
    html = logged_client.get("/").text
    # Meta e ponto de equilíbrio no mesmo cartão; sem "—" quando não há comparação.
    assert "goals-card" in html and 'class="delta flat"' not in html
    # Agentes: resumo + só os que esperam você; lista completa em /agentes.
    assert "agents-sum" in html and "Ver todos os agentes" in html
    # Atualização sozinha (blocos data-auto e quadro de pedidos).
    assert html.count("data-auto") >= 4 and 'hx-trigger="every 60s"' in html


def test_agentes_esperando_voce(logged_client, db):
    from app.services.dashboard import overview
    ov = overview(db)
    waiting = [a for a in ov.agents if a.needs_you]
    html = logged_client.get("/parciais/agentes").text
    assert "agentes ativos" in html
    for a in waiting:
        assert a.name in html
    for a in ov.agents:
        if not a.needs_you:
            assert f'<p class="agent-name">{a.name}</p>' not in html


def test_precificacao_em_grupos_com_subabas(logged_client):
    html = logged_client.get("/precificacao").text
    for group in ("Preços", "Concorrência", "Promoções", "Impostos e taxas"):
        assert group in html
    assert 'class="subtab is-active" href="/precificacao"' in html and "Sugestões de preço" in html
    assert "Como funciona?" in html and "Como é calculado?" in html
    catalog = logged_client.get("/precificacao/catalogo").text
    assert 'class="subtab is-active" href="/precificacao/catalogo"' in catalog and "Concorrentes" in catalog


def test_sugestoes_de_preco_sairam_do_estoque(logged_client):
    stock = logged_client.get("/estoque-precos").text
    assert "<title>Estoque" in stock and "/estoque-precos/preco/" not in stock
    page = logged_client.get("/precificacao/sugestoes")
    assert page.status_code == 200 and "Sugestões de preço" in page.text and "data-card" in page.text


def test_pedidos_com_botoes_rapidos_e_dias(logged_client):
    html = logged_client.get("/pedidos?periodo=30").text
    assert 'class="quick-chips"' in html and "situacao=a_enviar" in html
    assert 'class="day-sep"' in html and "Hoje · " in html
    assert "table-wrap is-tall" in html


def test_titulos_iguais_ao_menu(logged_client):
    for path, title in (("/margem", "Lucro real"), ("/financeiro/despesas", "Despesas"),
                        ("/calendario", "Datas fortes"), ("/margem/recebimentos", "Recebimentos")):
        assert f'<h1 class="page-title">{title}</h1>' in logged_client.get(path).text, path
