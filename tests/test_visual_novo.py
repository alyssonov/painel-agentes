"""Visual novo em teste: a chave no topo liga/desliga só para quem clicou."""

from tests.conftest import csrf_from

CSS = "/static/css/visual-novo.css"


def test_liga_e_desliga_o_visual_novo(logged_client):
    page = logged_client.get("/pedidos")
    assert CSS not in page.text and "Visual novo" in page.text
    token = csrf_from(page.text)
    r = logged_client.post("/visual", data={"csrf_token": token, "voltar": "/pedidos"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/pedidos"
    page = logged_client.get("/pedidos")
    assert CSS in page.text and "Voltar ao visual atual" in page.text
    logged_client.post("/visual", data={"csrf_token": token, "voltar": "/pedidos"})
    assert CSS not in logged_client.get("/pedidos").text


def test_nao_volta_para_outro_site(logged_client):
    token = csrf_from(logged_client.get("/").text)
    r = logged_client.post("/visual", data={"csrf_token": token, "voltar": "https://exemplo.com/x"}, follow_redirects=False)
    assert r.headers["location"] == "/x"
    r = logged_client.post("/visual", data={"csrf_token": token, "voltar": "//exemplo.com"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_precisa_do_codigo_de_seguranca(logged_client):
    r = logged_client.post("/visual", data={"voltar": "/"}, follow_redirects=False)
    assert r.status_code in (400, 403)


def test_saudacao_e_data_do_visual_novo():
    """Cabeçalho do visual novo: saudação pela hora da loja e a data por extenso."""
    from datetime import datetime

    from app.services.overview_extras import greeting

    assert greeting(datetime(2026, 12, 14, 9, 0)) == ("Bom dia", "Segunda-feira, 14 de dezembro")
    assert greeting(datetime(2026, 12, 14, 15, 0))[0] == "Boa tarde"
    assert greeting(datetime(2026, 12, 19, 22, 30)) == ("Boa noite", "Sábado, 19 de dezembro")
    assert greeting(datetime(2026, 12, 14, 3, 0))[0] == "Boa noite"
