"""Cores do painel escolhidas por cada pessoa (pedido do dono, 17/12/2026).

A escolha fica no próprio usuário (`users.theme`) e vale em qualquer computador onde ele entrar.
Não muda nada para as outras pessoas nem fala com nenhum marketplace.
"""

from fastapi import APIRouter, Depends, Form
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.themes import DEFAULT_THEME, THEMES
from app.models.user import User
from app.web.auth import current_user, verify_csrf

router = APIRouter()


def _safe_back(path: str) -> str:
    """Volta para a página de onde veio, só se for um endereço do próprio painel."""
    if path.startswith("/") and not path.startswith("//") and "\\" not in path and len(path) <= 500:
        return path
    return "/"


@router.post("/aparencia", dependencies=[Depends(verify_csrf)])
def choose_theme(tema: str = Form(""), voltar: str = Form("/"), db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    if tema in THEMES:
        user.theme = None if tema == DEFAULT_THEME else tema
        db.commit()
    return RedirectResponse(_safe_back(voltar), status_code=303)
