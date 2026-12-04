"""Equipe: quem acessa o painel, com qual papel e quais permissões.

Regras de segurança (conferidas aqui, no servidor):
- só mexe em pessoas da MESMA empresa de quem está editando;
- ninguém desativa a si mesmo nem tira de si a permissão de gerenciar a equipe;
- a empresa sempre fica com pelo menos uma pessoa ativa que gerencia a equipe;
- senha nova derruba as sessões abertas daquela pessoa (ver auth_version);
- toda mudança vai para o histórico com o valor anterior e o novo.
"""

import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.permissions import LABELS, PERMISSIONS, ROLES, TEAM, permissions_of, role_label
from app.core.security import hash_password, mask_email, password_problem
from app.core.tenant import company_of
from app.core.timeutil import to_local
from app.models.user import User
from app.web.auth import current_user, verify_csrf
from app.web.templating import NAV_ITEMS, flash, home_for, home_pages_for, render

NAV_LABELS = [(path, label) for path, label, _icon in NAV_ITEMS]

router = APIRouter(prefix="/equipe")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _team(db: Session) -> list[User]:
    # A tabela de usuários não tem o filtro automático (o login é global): filtra aqui.
    return list(db.scalars(select(User).where(User.company_id == company_of(db)).order_by(User.name)))


def _member(db: Session, user_id: int) -> User | None:
    member = db.get(User, user_id)
    return member if member and member.company_id == company_of(db) else None


def _snapshot(member: User) -> dict:
    """Como a pessoa está agora (para o histórico "antes → depois")."""
    return {"nome": member.name, "usuario": member.username, "papel": role_label(member.role), "ativo": member.is_active,
            "email": mask_email(member.email) if member.email else None, "criador": member.is_creator,
            "permissoes": sorted(LABELS[p] for p in member.effective_permissions),
            "abre_em": dict(NAV_LABELS).get(member.home_path or "/", "Visão geral")}


def _protected(member: User, user: User) -> bool:
    """A conta do criador do sistema só é alterada por ele mesmo."""
    return member.is_creator and member.id != user.id


def _handle(db: Session) -> str | None:
    from app.models.company import Company
    company = db.get(Company, company_of(db))
    return company.login_handle if company else None


def _email_error(db: Session, email: str, member: User | None, username: str | None) -> str | None:
    """E-mail é opcional, mas sem ele a pessoa precisa de um login usuario@loja."""
    if not email:
        if not username or not (_handle(db) or (member and member.is_creator)):
            return "Sem e-mail, a pessoa precisa de um usuário e de o @ da loja estar definido."
        return None
    if not _EMAIL.match(email):
        return "E-mail inválido."
    stmt = select(User).where(func.lower(User.email) == email)
    if member is not None:
        stmt = stmt.where(User.id != member.id)
    return "Esse e-mail já tem acesso ao painel." if db.scalar(stmt) else None


def _managers_left(db: Session, without: User, after: frozenset[str] | None = None, active: bool = True) -> int:
    """Quantas pessoas ativas continuariam gerenciando a equipe depois da mudança."""
    count = 0
    for m in _team(db):
        perms, is_active = m.effective_permissions, m.is_active
        if m.id == without.id:
            perms, is_active = (after if after is not None else perms), active
        count += int(is_active and TEAM in perms)
    return count


@router.get("")
def team_page(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    members = [{"m": m, "role": role_label(m.role), "custom": m.permissions is not None and m.role != "admin",
                "perms": m.effective_permissions, "homes": home_pages_for(m.effective_permissions),
                "home": dict(NAV_LABELS).get(home_for(m), "Visão geral"),
                "last_login": to_local(m.last_login_at).strftime("%d/%m/%Y %H:%M") if m.last_login_at else "nunca"}
               for m in _team(db)]
    from app.models.company import Company
    company = db.get(Company, company_of(db))
    from app.models.company import DEFAULT_COMPANY_ID
    creator_exists = db.scalar(select(User.id).where(User.is_creator.is_(True))) is not None
    return render(request, "team.html", {"members": members, "roles": ROLES, "permissions": PERMISSIONS,
                                         "handle": company.login_handle if company else None,
                                         "store_name": company.name if company else "",
                                         "can_become_creator": not creator_exists and user.role == "admin"
                                         and user.company_id == DEFAULT_COMPANY_ID}, db=db)


@router.get("/produtividade")
def productivity_page(request: Request, dias: int = 7, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    """O que cada pessoa fez no período (do Histórico e das Ações propostas)."""
    from app.services.team_stats import COLUMNS, team_stats

    dias = dias if dias in (1, 7, 30) else 7
    return render(request, "productivity.html", {"rows": team_stats(db, dias), "columns": COLUMNS, "dias": dias},
                  db=db)


@router.post("/criador", dependencies=[Depends(verify_csrf)])
def become_creator(request: Request, username: str = Form(""), tirar_email: str = Form(""),
                   db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Quem criou o sistema passa a entrar com nome@criador. Só uma vez, enquanto não há criador,
    e só um administrador da primeira loja (a do próprio criador)."""
    from app.models.company import DEFAULT_COMPANY_ID
    from app.services.login_names import CREATOR_HANDLE, clean, valid

    if db.scalar(select(User.id).where(User.is_creator.is_(True))) is not None or user.role != "admin" \
            or user.company_id != DEFAULT_COMPANY_ID:
        flash(request, "O criador do sistema já foi definido.", "erro")
        return RedirectResponse("/equipe", status_code=303)
    username = clean(username) or user.username or ""
    if not valid(username):
        flash(request, "Usuário: de 3 a 40 letras ou números, sem espaço (ex.: alysson).", "erro")
        return RedirectResponse("/equipe", status_code=303)
    if db.scalar(select(User).where(User.company_id == user.company_id, User.username == username,
                                    User.id != user.id)):
        flash(request, f"O usuário {username} já existe nesta loja.", "erro")
        return RedirectResponse("/equipe", status_code=303)
    before = _snapshot(user)
    user.is_creator, user.username = True, username
    if tirar_email:
        user.email = None
    audit.record(db, actor=f"user:{user.id}", event="equipe.criador_definido", target_type="user",
                 target_id=user.id, details={"antes": before, "depois": _snapshot(user)})
    db.commit()
    flash(request, f"Pronto: agora você entra com {username}@{CREATOR_HANDLE}.")
    return RedirectResponse("/equipe", status_code=303)


@router.post("/loja", dependencies=[Depends(verify_csrf)])
def save_handle(request: Request, handle: str = Form(""), name: str = Form(""), db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    """Nome da loja (aparece no topo de todas as telas) e o "@" do login (alysson@atacadao)."""
    from app.models.company import Company
    from app.services.login_names import CREATOR_HANDLE, clean, valid

    company = db.get(Company, company_of(db))
    new_name = " ".join(name.split())[:60]
    new = clean(handle.lstrip("@")) if handle.strip() else (company.login_handle or "")
    if name.strip() and len(new_name) < 2:
        flash(request, "Nome da loja: pelo menos 2 letras.", "erro")
        return RedirectResponse("/equipe", status_code=303)
    if new:
        if new == CREATOR_HANDLE:
            flash(request, f"O @{CREATOR_HANDLE} é reservado. Escolha outro (ex.: atacadao).", "erro")
            return RedirectResponse("/equipe", status_code=303)
        if not valid(new):
            flash(request, "Use de 3 a 40 letras ou números, sem espaço (ex.: atacadao).", "erro")
            return RedirectResponse("/equipe", status_code=303)
        if db.scalar(select(Company).where(Company.login_handle == new, Company.id != company.id)):
            flash(request, f"O @{new} já está em uso por outra loja.", "erro")
            return RedirectResponse("/equipe", status_code=303)
    before = {"nome": company.name, "arroba": company.login_handle}
    company.login_handle = new or None
    company.name = new_name or company.name
    after = {"nome": company.name, "arroba": company.login_handle}
    if before == after:
        flash(request, "Nada mudou.")
        return RedirectResponse("/equipe", status_code=303)
    audit.record(db, actor=f"user:{user.id}", event="equipe.loja_login", details={"antes": before, "depois": after})
    db.commit()
    flash(request, f"Pronto: {company.name}" + (f" — login da equipe: usuario@{new}." if new else "."))
    return RedirectResponse("/equipe", status_code=303)


def _username_error(db: Session, username: str, member_id: int | None) -> str | None:
    from app.services.login_names import valid
    if not valid(username):
        return "Usuário: de 3 a 40 letras ou números, sem espaço (ex.: alysson)."
    stmt = select(User).where(User.company_id == company_of(db), User.username == username)
    if member_id:
        stmt = stmt.where(User.id != member_id)
    if db.scalar(stmt):
        return f"O usuário {username} já existe nesta loja."
    return None


@router.post("/novo", dependencies=[Depends(verify_csrf)])
def add_member(request: Request, name: str = Form(""), email: str = Form(""), role: str = Form("operador"),
               password: str = Form(""), username: str = Form(""), db: Session = Depends(get_db),
               user: User = Depends(current_user)):
    from app.services.login_names import clean, suggest_username

    name, email = name.strip(), email.strip().lower()
    username = clean(username) or suggest_username(db, company_of(db), name)
    error = None
    if not name:
        error = "Informe o nome."
    elif role not in ROLES:
        error = "Escolha um papel da lista."
    elif problem := password_problem(password):
        error = problem
    else:
        error = _email_error(db, email, None, username) or _username_error(db, username, None)
    if error:
        flash(request, error, "erro")
        return RedirectResponse("/equipe", status_code=303)
    member = User(name=name, email=email or None, role=role, company_id=company_of(db), password_hash=hash_password(password),
                  username=username)
    db.add(member)
    db.flush()
    audit.record(db, actor=f"user:{user.id}", event="equipe.pessoa_adicionada", target_type="user",
                 target_id=member.id, details={"depois": _snapshot(member)})
    db.commit()
    flash(request, f"{name} foi adicionado(a) como {role_label(role)}. Passe a senha provisória pessoalmente.")
    return RedirectResponse("/equipe", status_code=303)


@router.post("/{user_id}", dependencies=[Depends(verify_csrf)])
async def update_member(user_id: int, request: Request, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    form = await request.form()
    member = _member(db, user_id)
    if member is None or _protected(member, user):
        flash(request, "Pessoa não encontrada." if member is None else "Só o criador do sistema altera a própria conta.",
              "erro")
        return RedirectResponse("/equipe", status_code=303)
    role = str(form.get("role") or member.role)
    if role not in ROLES:
        flash(request, "Escolha um papel da lista.", "erro")
        return RedirectResponse("/equipe", status_code=303)
    custom = None
    if form.get("personalizar") and role != "admin":
        custom = sorted({str(p) for p in form.getlist("perm")} & set(LABELS))
    active = form.get("ativo") == "1"
    new_perms = permissions_of(role, custom)

    if member.id == user.id and (not active or TEAM not in new_perms):
        flash(request, "Você não pode se desativar nem tirar de si a permissão de gerenciar a equipe.", "erro")
        return RedirectResponse("/equipe", status_code=303)
    if _managers_left(db, member, new_perms, active) == 0:
        flash(request, "A loja precisa de pelo menos uma pessoa ativa que gerencia a equipe.", "erro")
        return RedirectResponse("/equipe", status_code=303)

    from app.services.login_names import clean
    username = clean(str(form.get("username") or "")) or member.username
    if username and username != member.username and (problem := _username_error(db, username, member.id)):
        flash(request, problem, "erro")
        return RedirectResponse("/equipe", status_code=303)
    email = str(form.get("email") or "").strip().lower() if "email" in form else (member.email or "")
    if email != (member.email or "") and (problem := _email_error(db, email, member, username)):
        flash(request, problem, "erro")
        return RedirectResponse("/equipe", status_code=303)
    before = _snapshot(member)
    member.username = username
    member.email = email or None
    member.name = str(form.get("name") or member.name).strip()[:120] or member.name
    member.role, member.permissions, member.is_active = role, custom, active
    if "home" in form:
        home = str(form.get("home") or "/")
        member.home_path = home if home != "/" and home in dict(home_pages_for(member.effective_permissions)) else None
    after = _snapshot(member)
    if before != after:
        audit.record(db, actor=f"user:{user.id}", event="equipe.pessoa_alterada", target_type="user",
                     target_id=member.id, details={"antes": before, "depois": after})
    db.commit()
    flash(request, f"Alterações de {member.name} salvas." if before != after else "Nada mudou.")
    return RedirectResponse("/equipe", status_code=303)


@router.post("/{user_id}/senha", dependencies=[Depends(verify_csrf)])
def reset_password(user_id: int, request: Request, password: str = Form(""), db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    member = _member(db, user_id)
    if member is None or _protected(member, user):
        flash(request, "Pessoa não encontrada." if member is None else "Só o criador do sistema altera a própria conta.",
              "erro")
        return RedirectResponse("/equipe", status_code=303)
    if problem := password_problem(password):
        flash(request, problem, "erro")
        return RedirectResponse("/equipe", status_code=303)
    member.password_hash = hash_password(password)  # muda o auth_version: derruba as sessões abertas
    member.failed_logins, member.locked_until = 0, None
    audit.record(db, actor=f"user:{user.id}", event="equipe.senha_redefinida", target_type="user",
                 target_id=member.id)  # a senha nunca vai para o histórico
    db.commit()
    if member.id == user.id:
        flash(request, "Sua senha foi trocada. Entre de novo com a senha nova.")
        return RedirectResponse("/login", status_code=303)
    flash(request, f"Senha de {member.name} redefinida. Ela precisa entrar de novo.")
    return RedirectResponse("/equipe", status_code=303)
