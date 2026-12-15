"""Modo Apple em teste (pedido do dono em 15/12/2026).

Mostra o painel como a Apple faria começando do zero (prévia de 15/12/2026), no modo
claro ou escuro, só para quem ligou: a escolha fica na sessão de quem está logado.
Não muda dados, não fala com ninguém e não altera o painel das outras pessoas.
"""

from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.models.user import User
from app.web.auth import current_user, verify_csrf

router = APIRouter()
SESSION_KEY = "modo_apple"
MODES = ("claro", "escuro")


def _same_site_path(url: str) -> str:
    """Volta para a mesma página, só dentro do painel (nunca para outro site)."""
    path = urlparse(url or "").path or "/"
    return path if path.startswith("/") and not path.startswith("//") else "/"


@router.post("/modo-apple", dependencies=[Depends(verify_csrf)])
def set_apple_mode(request: Request, modo: str = Form(""), voltar: str = Form("/"),
                   user: User = Depends(current_user)):
    """Liga no modo claro ou escuro; qualquer outro valor desliga."""
    if modo in MODES:
        request.session[SESSION_KEY] = modo
    else:
        request.session.pop(SESSION_KEY, None)
    return RedirectResponse(_same_site_path(voltar), status_code=303)
