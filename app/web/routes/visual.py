"""Visual novo em teste (pedido do dono em 14/12/2026).

Liga ou desliga o "formato Apple" do painel só para quem clicou: fica guardado na
sessão de quem está logado. Não muda dados, não fala com ninguém e não altera o
painel das outras pessoas. Quando o dono aprovar, o visual passa para o app.css.
"""

from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.models.user import User
from app.web.auth import current_user, verify_csrf

router = APIRouter()
SESSION_KEY = "visual_novo"


def _same_site_path(url: str) -> str:
    """Volta para a mesma página, só dentro do painel (nunca para outro site)."""
    path = urlparse(url or "").path or "/"
    return path if path.startswith("/") and not path.startswith("//") else "/"


@router.post("/visual", dependencies=[Depends(verify_csrf)])
def toggle_visual(request: Request, voltar: str = Form("/"), user: User = Depends(current_user)):
    request.session[SESSION_KEY] = not request.session.get(SESSION_KEY, False)
    return RedirectResponse(_same_site_path(voltar), status_code=303)
