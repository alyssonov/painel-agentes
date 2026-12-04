"""Página inicial por pessoa: escolhida em Equipe, abre depois do login."""

from app.models.user import User
from tests.conftest import csrf_from, login


def test_escolhe_e_abre_depois_do_login(client, db, user):
    assert login(client).headers["location"] == "/"
    html = client.get("/equipe").text
    assert "Abre o painel em" in html and 'name="home"' in html
    r = client.post(f"/equipe/{user.id}", data={"csrf_token": csrf_from(html), "name": user.name, "role": user.role,
                                               "ativo": "1", "home": "/pedidos"}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert db.get(User, user.id).home_path == "/pedidos"
    client.post("/logout", data={"csrf_token": csrf_from(client.get("/").text)})
    assert login(client).headers["location"] == "/pedidos"


def test_pagina_que_nao_pode_abrir_volta_para_a_visao_geral(db, user):
    from app.web.templating import home_for

    user.home_path = "/equipe"
    user.role, user.permissions = "operador", None
    assert home_for(user) == "/"
    user.home_path = "/qualquer-coisa"
    assert home_for(user) == "/"
