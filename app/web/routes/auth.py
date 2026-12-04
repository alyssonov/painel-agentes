"""Telas de entrar e sair."""

from datetime import timedelta

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import audit
from app.core.db import get_db, utcnow
from app.core.security import get_or_create_csrf_token, mask_email, verify_password
from app.core.tenant import set_company
from app.web.auth import SESSION_AUTH_VERSION_KEY, SESSION_USER_KEY, auth_version, verify_csrf
from app.web.templating import render
from app.core.text import plural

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
                      {"error": f"Muitas tentativas. Tente de novo em {plural(minutes, 'minuto')}.", "email": email},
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
    from app.web.templating import home_for

    return RedirectResponse(home_for(user), status_code=303)


@router.post("/logout", dependencies=[Depends(verify_csrf)])
def logout(request: Request, db: Session = Depends(get_db)):
    user_id = request.session.get(SESSION_USER_KEY)
    if user_id:
        audit.record(db, actor=f"user:{user_id}", event="logout", target_type="user", target_id=user_id)
        db.commit()
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
