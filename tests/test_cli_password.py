"""Esqueceu a senha: `python tarefas.py user` redefine pelo login usuario@loja ou nome@criador."""

from types import SimpleNamespace

from app import cli
from app.core.security import verify_password
from app.models.user import User


def _run(monkeypatch, db, login, password="novaSenha12345"):
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt="": password)
    return cli.cmd_create_user(SimpleNamespace(email=login, name=None))


def test_criador_sem_email_redefine_a_senha(monkeypatch, db, user):
    user.is_creator, user.username, user.email = True, "alysson", None
    user.failed_logins, user.is_active = 3, False
    db.commit()
    assert _run(monkeypatch, db, "alysson@criador") == 0
    db.expire_all()
    me = db.get(User, user.id)
    assert verify_password(me.password_hash, "novaSenha12345") and me.is_active and me.failed_logins == 0
    assert db.query(User).count() == 1  # não criou ninguém novo


def test_login_desconhecido_sem_email_nao_cria_usuario(monkeypatch, db, user):
    assert _run(monkeypatch, db, "fulano@criador") == 1
    assert db.query(User).count() == 1
