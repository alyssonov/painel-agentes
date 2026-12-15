"""Tarefas do dia (Operação → Tarefas): cada pessoa marca o que fez; quem gerencia cria as tarefas."""

import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import audit
from app.core.db import get_db
from app.core.permissions import TEAM
from app.core.tenant import company_of
from app.core.timeutil import local_today
from app.models import Task
from app.models.user import User
from app.services.tasks import REPEAT_LABELS, for_user, today_tasks, toggle
from app.web.auth import current_user, verify_csrf
from app.web.templating import flash, render

router = APIRouter(prefix="/tarefas")
_TIME = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


@router.get("")
def tasks_page(request: Request, todas: int = 0, db: Session = Depends(get_db), user: User = Depends(current_user)):
    items = today_tasks(db, local_today())
    manage = user.can(TEAM)
    shown = items if (todas and manage) else for_user(items, user.id)
    people = list(db.scalars(select(User).where(User.company_id == company_of(db), User.is_active.is_(True))
                             .order_by(User.name)))
    all_tasks = list(db.scalars(select(Task).where(Task.is_active.is_(True)).order_by(Task.title))) if manage else []
    # "O que pede atenção" em detalhe (pedido do dono, 15/12/2026): todos os avisos abertos, por tipo,
    # com a página onde se resolve cada um. Só leitura: o botão só abre a página.
    from app.services import alert_filter
    from app.services.dashboard import open_alerts
    from app.services.overview_extras import alert_action

    alerts = open_alerts(db)
    return render(request, "tasks.html", {
        "alert_groups": alert_filter.grouped(alerts), "alert_count": len(alerts), "alert_action": alert_action,
        "items": shown, "todas": bool(todas and manage), "manage": manage, "people": people,
        "repeats": REPEAT_LABELS, "all_tasks": all_tasks, "names": {p.id: p.name for p in people},
        "done_count": sum(1 for i in shown if i.done), "today": local_today(),
    }, db=db)


@router.post("/{task_id}/feita", dependencies=[Depends(verify_csrf)])
def mark_done(task_id: int, request: Request, todas: int = Form(0), db: Session = Depends(get_db),
              user: User = Depends(current_user)):
    task = db.get(Task, task_id)
    if task is None:
        return RedirectResponse("/tarefas", status_code=303)
    done = toggle(db, task, local_today(), user.id)
    audit.record(db, actor=f"user:{user.id}", event="tarefa.feita" if done else "tarefa.desmarcada",
                 target_type="tarefa", target_id=task.id, details={"tarefa": task.title})
    db.commit()
    return RedirectResponse("/tarefas" + ("?todas=1" if todas else ""), status_code=303)


@router.post("/nova", dependencies=[Depends(verify_csrf)])
def create_task(request: Request, title: str = Form(""), assignee: str = Form(""), repeat: str = Form("dias_uteis"),
                due_time: str = Form(""), on_date: str = Form(""), db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    from datetime import date

    title = " ".join(title.split())[:160]
    due_time = due_time.strip()
    if not title or repeat not in REPEAT_LABELS or (due_time and not _TIME.match(due_time)):
        flash(request, "Escreva a tarefa e escolha quando ela se repete (horário no formato 10:00).", "erro")
        return RedirectResponse("/tarefas?todas=1", status_code=303)
    try:
        day = date.fromisoformat(on_date) if repeat == "uma_vez" else None
    except ValueError:
        day = None
    if repeat == "uma_vez" and day is None:
        day = local_today()
    owner = int(assignee) if assignee.isdigit() and db.get(User, int(assignee)) else None
    task = Task(title=title, assignee_id=owner, repeat=repeat, on_date=day, due_time=due_time or None)
    db.add(task)
    db.flush()
    audit.record(db, actor=f"user:{user.id}", event="tarefa.criada", target_type="tarefa", target_id=task.id,
                 details={"tarefa": title, "repete": REPEAT_LABELS[repeat]})
    db.commit()
    flash(request, "Tarefa criada.")
    return RedirectResponse("/tarefas?todas=1", status_code=303)


@router.post("/{task_id}/remover", dependencies=[Depends(verify_csrf)])
def remove_task(task_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    task = db.get(Task, task_id)
    if task is not None:
        task.is_active = False  # some da lista; o que já foi feito continua no histórico
        audit.record(db, actor=f"user:{user.id}", event="tarefa.removida", target_type="tarefa", target_id=task.id,
                     details={"tarefa": task.title})
        db.commit()
        flash(request, "Tarefa removida.")
    return RedirectResponse("/tarefas?todas=1", status_code=303)
