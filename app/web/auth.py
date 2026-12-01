"""Login, sessão e proteção CSRF do painel."""

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.permissions import required_permission
from app.core.security import csrf_is_valid
from app.core.tenant import set_company
from app.models.user import User

SESSION_USER_KEY = "user_id"
SESSION_AUTH_VERSION_KEY = "auth_v"


class LoginRequired(Exception):
    """A página exige login."""


class PermissionDenied(Exception):
    """A pessoa está logada, mas o papel dela não permite esta página/ação."""

    def __init__(self, permission: str) -> None:
        super().__init__(permission)
        self.permission = permission


class CsrfFailed(Exception):
    """O formulário não trouxe um token anti-CSRF válido."""


def auth_version(user: User) -> str:
    """Muda quando a senha muda — derruba as sessões antigas automaticamente."""
    return user.password_hash[-16:]


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Dependência: devolve o usuário logado ou manda para a tela de login."""
    user_id = request.session.get(SESSION_USER_KEY)
    user = db.get(User, user_id) if user_id else None
    if (
        user is None
        or not user.is_active
        or request.session.get(SESSION_AUTH_VERSION_KEY) != auth_version(user)
    ):
        request.session.pop(SESSION_USER_KEY, None)
        raise LoginRequired()
    # Daqui em diante, toda consulta desta requisição só vê os dados da empresa do usuário.
    set_company(db, user.company_id)
    request.state.user = user
    # Permissão conferida no servidor, pela tabela única de app/core/permissions.py.
    needed = required_permission(request.method, request.url.path)
    if not user.can(needed):
        raise PermissionDenied(needed)
    return user


async def verify_csrf(request: Request) -> None:
    """Dependência para toda rota POST: confere o token anti-CSRF."""
    submitted = request.headers.get("X-CSRF-Token")
    if not submitted:
        form = await request.form()
        value = form.get("csrf_token")
        submitted = value if isinstance(value, str) else None
    if not csrf_is_valid(request.session, submitted):
        raise CsrfFailed()


def login_required_handler(request: Request, _exc: LoginRequired) -> Response:
    """Sem login: HTMX recebe um redirecionamento de página inteira; o resto, um 303."""
    if request.headers.get("HX-Request"):
        return Response(status_code=200, headers={"HX-Redirect": "/login"})
    return RedirectResponse("/login", status_code=303)


def permission_denied_handler(request: Request, exc: PermissionDenied) -> Response:
    """Página amigável de "sem permissão" (403)."""
    from app.core.permissions import LABELS
    from app.web.templating import render
    if request.headers.get("HX-Request"):
        return Response("Você não tem permissão para isso.", status_code=403, media_type="text/plain; charset=utf-8")
    return render(request, "sem_permissao.html", {"permission_label": LABELS.get(exc.permission, exc.permission)},
                  status_code=403)


def csrf_failed_handler(request: Request, _exc: CsrfFailed) -> Response:
    """Formulário com token vencido (página aberta havia muito tempo, painel reiniciado, aba
    restaurada pelo navegador…). Nada é feito. No login, a tela volta já com um token novo; nas
    outras, uma página simples explica e leva de volta."""
    from urllib.parse import urlsplit

    from app.web.templating import render

    message = "A página estava aberta havia muito tempo. Tente de novo."
    if request.headers.get("HX-Request"):
        return Response("A página estava aberta havia muito tempo. Recarregue (F5) e tente de novo.",
                        status_code=403, media_type="text/plain; charset=utf-8")
    if request.url.path == "/login":
        response = render(request, "login.html", {"error": message}, status_code=403)
    else:
        referer = urlsplit(request.headers.get("referer") or "")
        same_site = referer.netloc in ("", request.url.netloc) and referer.path.startswith("/") \
            and not referer.path.startswith("//")
        back = (referer.path + (f"?{referer.query}" if referer.query else "")) if same_site else "/"
        response = render(request, "sessao_vencida.html", {"back": back}, status_code=403)
    response.headers["Cache-Control"] = "no-store"
    return response
