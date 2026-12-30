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
    assert "Loja e login" in page.text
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


def test_criador_entra_com_arroba_criador_e_sem_email(logged_client, client, db, user):
    company = db.get(Company, user.company_id)
    company.login_handle = "atacadao"
    db.commit()
    page = logged_client.get("/equipe")
    assert "Login de criador do sistema" in page.text
    r = logged_client.post("/equipe/criador", data={"csrf_token": csrf_from(page.text), "username": "alysson",
                                                    "tirar_email": "1"}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    me = db.get(User, user.id)
    assert me.is_creator and me.username == "alysson" and me.email is None
    assert find_user(db, "alysson@criador").id == user.id
    assert find_user(db, "alysson@atacadao").id == user.id  # o @ da loja também vale
    page = logged_client.get("/equipe")
    assert "Login de criador do sistema" not in page.text  # só uma vez
    assert "alysson@criador" in page.text
    # o @criador é reservado: nenhuma loja pode usar
    logged_client.post("/equipe/loja", data={"csrf_token": csrf_from(page.text), "handle": "criador"})
    db.expire_all()
    assert db.get(Company, user.company_id).login_handle == "atacadao"


def test_conta_do_criador_so_ele_altera(logged_client, db, user):
    from app.core.security import hash_password
    creator = User(name="Criador", email=None, username="dono", is_creator=True, role="admin",
                   company_id=user.company_id, password_hash=hash_password(TEST_PASSWORD))
    db.add(creator)
    db.commit()
    page = logged_client.get("/equipe")
    assert "só ele mesmo altera" in page.text
    token = csrf_from(page.text)
    logged_client.post(f"/equipe/{creator.id}", data={"csrf_token": token, "role": "operador", "ativo": "0"})
    logged_client.post(f"/equipe/{creator.id}/senha", data={"csrf_token": token, "password": "outraSenha12345"})
    db.expire_all()
    c = db.get(User, creator.id)
    assert c.is_active and c.role == "admin" and c.password_hash == creator.password_hash


def test_pessoa_sem_email_precisa_de_usuario_e_arroba(logged_client, db, user):
    page = logged_client.get("/equipe")
    data = {"csrf_token": csrf_from(page.text), "name": "João", "email": "", "role": "operador",
            "password": "senhaJoao12345"}
    logged_client.post("/equipe/novo", data=data)
    assert db.scalar(select(User).where(User.name == "João")) is None  # sem @ da loja, sem e-mail: recusa
    db.get(Company, user.company_id).login_handle = "atacadao"
    db.commit()
    logged_client.post("/equipe/novo", data=data)
    joao = db.scalar(select(User).where(User.name == "João"))
    assert joao is not None and joao.email is None and find_user(db, "joao@atacadao").id == joao.id


def test_nome_da_loja_no_topo_editado_em_equipe(logged_client, db, user):
    page = logged_client.get("/equipe")
    assert "Nome da loja" in page.text
    r = logged_client.post("/equipe/loja", data={"csrf_token": csrf_from(page.text), "name": "  Atacadão   Motopeças ",
                                                 "handle": "atacadao"}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    company = db.get(Company, user.company_id)
    assert (company.name, company.login_handle) == ("Atacadão Motopeças", "atacadao")
    html = logged_client.get("/").text
    # Desde 30/12/2026 o topo mostra a data de hoje no lugar do nome da loja (pedido do dono).
    assert 'class="store-chip"' not in html and 'class="today-chip"' in html
    assert '<a class="today-chip" href="/margem/recebimentos"' in html  # a data abre Recebimentos
    # só o nome, sem mexer no @
    logged_client.post("/equipe/loja", data={"csrf_token": csrf_from(html), "name": "Atacadão", "handle": ""})
    db.expire_all()
    assert (db.get(Company, user.company_id).name, db.get(Company, user.company_id).login_handle) == ("Atacadão", "atacadao")
