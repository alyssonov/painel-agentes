"""Etapa 2 — identidade visual: tema escuro, menu por módulos e Visão geral do mês."""

from app.web.templating import active_nav
from tests.conftest import csrf_from


def test_menu_marca_o_item_mais_especifico():
    assert active_nav("/") == "/"
    assert active_nav("/margem") == "/margem"
    assert active_nav("/margem/venda") == "/margem"
    assert active_nav("/margem/graficos") == "/margem/graficos"
    assert active_nav("/precificacao/taxas") == "/precificacao"
    assert active_nav("/integracoes/shopee/conectar") == "/integracoes"
    assert active_nav("/login") == ""  # página fora do menu: nada marcado


def test_tema_unico_escuro_sem_botao_de_trocar(logged_client):
    """Decisão do dono (01/12/2026): só o tema escuro, identidade do Gerente do Ano."""
    html = logged_client.get("/").text
    assert "data-theme" not in html and 'action="/tema"' not in html and "Usar tema claro" not in html
    for title in ("Operação", "Atendimento", "Financeiro", "Inteligência"):
        assert title in html
    assert "Este mês" in html and "Por marketplace" in html
    token = csrf_from(html)
    assert logged_client.post("/tema", data={"csrf_token": token}).status_code in (404, 405)


def test_formularios_de_edicao_so_salvam_quando_algo_muda(logged_client):
    """Botão "Salvar" apagado até mudar algo (data-salvar + app.js) nas telas de configuração."""
    for url in ("/precificacao/impostos", "/relatorios?aba=email", "/automacoes", "/agentes", "/precificacao/taxas"):
        assert "data-salvar" in logged_client.get(url).text, url
    js = logged_client.get("/static/js/app.js").text
    assert "form[data-salvar]" in js and "Salvando…" in js


def test_logos_com_versao_para_o_navegador_nao_usar_copia_antiga(client):
    """Logo e ícones levam ?v=… (muda a cada vez que o painel liga): nada de logo antigo guardado no navegador."""
    html = client.get("/login").text
    assert "/static/img/logo-gerente-do-ano.svg?v=" in html and "/static/img/robo-cabeca.svg?v=" in html
