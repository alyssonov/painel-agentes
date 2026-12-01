"""Telas de entrar e sair."""

from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import audit
from app.core.db import get_db, utcnow
from app.core.security import get_or_create_csrf_token, mask_email, verify_password
from app.core.tenant import set_company
from app.models.user import User
from app.web.auth import SESSION_AUTH_VERSION_KEY, SESSION_USER_KEY, auth_version, current_user, verify_csrf
from app.web.templating import render

router = APIRouter()

_GENERIC_ERROR = "E-mail ou senha incorretos."


@router.get("/login")
def login_page(request: Request):
    if request.session.get(SESSION_USER_KEY):
        return RedirectResponse("/", status_code=303)
    response = render(request, "login.html")
    # Sem cópia guardada: o navegador sempre pega a tela com um token novo (aba restaurada,
    # botão voltar…), senão o "Entrar" falharia com sessão expirada.
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/login", dependencies=[Depends(verify_csrf)])
def login_submit(
    request: Request,
    login: str = Form(""),
    password: str = Form(...),
    email: str = Form(""),
    db: Session = Depends(get_db),
):
    """Entrar com usuario@loja (como no Olist) ou com o e-mail."""
    from app.services.login_names import find_user

    settings = get_settings()
    email = (login or email).strip().lower()  # "email" = nome antigo do campo
    user = find_user(db, email)
    now = utcnow()

    if user and user.locked_until and user.locked_until > now:
        minutes = max(1, int((user.locked_until - now).total_seconds() // 60) + 1)
        audit.record(db, actor="system", event="login.bloqueado", details={"email": mask_email(email)})
        db.commit()
        return render(request, "login.html",
                      {"error": f"Muitas tentativas. Tente de novo em {minutes} minuto(s).", "email": email},
                      status_code=429)

    if not user or not user.is_active or not verify_password(user.password_hash, password):
        if user:
            user.failed_logins += 1
            if user.failed_logins >= settings.login_max_attempts:
                user.locked_until = now + timedelta(minutes=settings.login_lock_minutes)
                user.failed_logins = 0
        audit.record(db, actor="system", event="login.falhou", details={"email": mask_email(email)})
        db.commit()
        return render(request, "login.html", {"error": _GENERIC_ERROR, "email": email}, status_code=401)

    set_company(db, user.company_id)  # o registro do login fica na empresa do usuário
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    audit.record(db, actor=f"user:{user.id}", event="login.ok", target_type="user", target_id=user.id)
    db.commit()

    # Sessão nova a cada login (evita reaproveitar uma sessão antiga).
    request.session.clear()
    request.session[SESSION_USER_KEY] = user.id
    request.session[SESSION_AUTH_VERSION_KEY] = auth_version(user)
    get_or_create_csrf_token(request.session)
    return RedirectResponse("/", status_code=303)


@router.post("/logout", dependencies=[Depends(verify_csrf)])
def logout(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get(SESSION_USER_KEY)
    if user_id:
        audit.record(db, actor=f"user:{user_id}", event="logout", target_type="user", target_id=user_id)
        db.commit()
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@router.post("/tema", dependencies=[Depends(verify_csrf)])
def toggle_theme(request: Request, user: User = Depends(current_user)):
    """Alterna entre o tema escuro (padrão) e o claro; a escolha fica guardada no navegador por 1 ano."""
    from app.web.templating import THEME_COOKIE

    new = "dark" if request.cookies.get(THEME_COOKIE) == "light" else "light"
    # Volta para a mesma página (só endereços do próprio painel).
    referer = request.headers.get("referer") or "/"
    path = urlsplit(referer).path or "/"
    if not path.startswith("/") or path.startswith("//"):
        path = "/"
    response = RedirectResponse(path, status_code=303)
    response.set_cookie(THEME_COOKIE, new, max_age=365 * 24 * 3600, httponly=True, samesite="lax",
                        secure=get_settings().session_cookie_secure)
    return response
