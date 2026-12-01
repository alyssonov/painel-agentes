"""Login no formato usuario@loja (como no Olist).

O que vem depois do @ é o "@" da loja (companies.login_handle); o que vem antes é o usuário
dentro da loja (users.username). O e-mail continua valendo como login.

``@criador`` é reservado: é o login de quem criou o sistema (users.is_creator), acima das lojas.
"""

import re
import unicodedata

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.company import Company
from app.models.user import User

CREATOR_HANDLE = "criador"
HANDLE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,38}[a-z0-9]$")


def clean(text: str | None) -> str:
    """Sem acento, minúsculas, só letras, números, ponto, hífen e sublinhado."""
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9._-]+", "", plain.replace(" ", ""))


def valid(handle: str) -> bool:
    return bool(HANDLE_RE.match(handle or ""))


def suggest_username(db: Session, company_id: int, name: str) -> str:
    """Primeiro nome sem acento ("Alysson Silva" → "alysson"), com número se já existir."""
    base = clean((name or "").split(" ")[0]) or "usuario"
    base = base if len(base) >= 3 else (base + "user")[:3]
    taken = set(db.scalars(select(User.username).where(User.company_id == company_id)))
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}{n}", n + 1
    return candidate


def find_user(db: Session, login: str) -> User | None:
    """usuario@loja → usuário daquela loja; senão, procura pelo e-mail."""
    login = (login or "").strip().lower()
    if "@" in login:
        username, _, handle = login.rpartition("@")
        if handle == CREATOR_HANDLE:
            return db.scalar(select(User).where(User.is_creator.is_(True), User.username == username))
        company = db.scalar(select(Company).where(Company.login_handle == handle))
        if company is not None:
            user = db.scalar(select(User).where(User.company_id == company.id, User.username == username))
            if user is not None:
                return user
    return db.scalar(select(User).where(func.lower(User.email) == login))
