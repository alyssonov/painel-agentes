"""Modo Apple em teste (pedido do dono, 15/12/2026): só muda a sessão de quem ligou."""

from datetime import date

from app.services.overview_extras import long_date
from tests.conftest import csrf_from

CSS = "/static/css/modo-apple.css"


def _token(client):
    return csrf_from(client.get("/pedidos").text)


def test_liga_claro_escuro_e_desliga(logged_client):
    assert CSS not in logged_client.get("/").text
    token = _token(logged_client)
    r = logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "claro", "voltar": "/pedidos"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/pedidos"
    page = logged_client.get("/").text
    assert CSS in page and 'data-apple="claro"' in page and "Resumo" in page and "Sair do modo Apple" in page
    logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "escuro", "voltar": "/"})
    assert 'data-apple="escuro"' in logged_client.get("/").text
    logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "", "voltar": "/"})
    page = logged_client.get("/").text
    assert CSS not in page and "data-apple" not in page and "Modo Apple" in page


def test_valor_estranho_desliga_e_nao_vai_para_outro_site(logged_client):
    token = _token(logged_client)
    r = logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "roxo", "voltar": "https://exemplo.com/x"}, follow_redirects=False)
    assert r.headers["location"] == "/x"
    assert "data-apple" not in logged_client.get("/").text
    r = logged_client.post("/modo-apple", data={"csrf_token": token, "modo": "claro", "voltar": "//exemplo.com"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_exige_csrf(logged_client):
    r = logged_client.post("/modo-apple", data={"modo": "claro"}, follow_redirects=False)
    assert r.status_code in (400, 403)


def test_data_por_extenso():
    assert long_date(date(2026, 12, 15)) == "Terça-feira, 15 de dezembro"
    assert long_date(date(2026, 12, 19)) == "Sábado, 19 de dezembro"
