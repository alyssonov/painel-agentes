"""Login usuario@loja (como no Olist) e o e-mail continuando a valer."""

from sqlalchemy import select

from app.models.company import Company
from app.models.user import User
from app.services.login_names import clean, find_user, suggest_username
from tests.conftest import TEST_PASSWORD, csrf_from


def test_limpa_e_sugere(db, user):
    assert clean("Atacadão Motopeças") == "atacadaomotopecas"
    assert suggest_username(db, user.company_id, "Álvaro Souza") == "alvaro"


def test_entrar_com_usuario_arroba_loja(client, db, user):
    company = db.get(Company, user.company_id)
    company.login_handle = "atacadao"
    user.username = "alysson"
    db.commit()
    assert find_user(db, "Alysson@Atacadao").id == user.id
    assert find_user(db, user.email).id == user.id  # o e-mail continua valendo
    assert find_user(db, "outro@atacadao") is None
    page = client.get("/login")
    r = client.post("/login", data={"csrf_token": csrf_from(page.text), "login": "alysson@atacadao",
                                    "password": TEST_PASSWORD}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_equipe_define_o_arroba_e_o_usuario(logged_client, db, user):
    page = logged_client.get("/equipe")
    assert "Login da loja" in page.text
    r = logged_client.post("/equipe/loja", data={"csrf_token": csrf_from(page.text), "handle": "@Atacadão"},
                           follow_redirects=True)
    db.expire_all()
    assert db.get(Company, user.company_id).login_handle == "atacadao"
    page = logged_client.get("/equipe")
    logged_client.post("/equipe/novo", data={"csrf_token": csrf_from(page.text), "name": "Ana Lima",
                                             "email": "ana@loja.com", "role": "atendimento",
                                             "password": "senha-forte-123"})
    db.expire_all()
    assert db.scalar(select(User).where(User.email == "ana@loja.com")).username == "ana"
    r = logged_client.post("/equipe/novo", data={"csrf_token": csrf_from(page.text), "name": "Ana Souza",
                                                 "email": "ana2@loja.com", "role": "atendimento",
                                                 "password": "senha-forte-123", "username": "ana"},
                           follow_redirects=True)
    assert "já existe nesta loja" in r.text
