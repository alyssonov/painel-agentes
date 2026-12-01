"""Tarefas do dia da equipe: quais valem hoje, quem é o responsável e o que já foi feito."""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.tenant import company_of
from app.models import Task, TaskDone
from app.models.user import User

WEEKDAYS = ["seg", "ter", "qua", "qui", "sex", "sab", "dom"]
REPEAT_LABELS = {"todo_dia": "Todo dia", "dias_uteis": "Dias úteis (seg a sex)", "uma_vez": "Só uma vez",
                 "seg": "Toda segunda", "ter": "Toda terça", "qua": "Toda quarta", "qui": "Toda quinta",
                 "sex": "Toda sexta", "sab": "Todo sábado", "dom": "Todo domingo"}


def applies(task: Task, day: date) -> bool:
    if not task.is_active:
        return False
    if task.repeat == "uma_vez":
        return task.on_date == day
    if task.repeat == "todo_dia":
        return True
    if task.repeat == "dias_uteis":
        return day.weekday() < 5
    return task.repeat in WEEKDAYS and WEEKDAYS.index(task.repeat) == day.weekday()


@dataclass
class TodayTask:
    task: Task
    assignee: str | None
    done: TaskDone | None
    done_by: str | None


def today_tasks(db: Session, day: date) -> list[TodayTask]:
    users = {u.id: u.name for u in db.scalars(select(User).where(User.company_id == company_of(db)))}
    done = {d.task_id: d for d in db.scalars(select(TaskDone).where(TaskDone.day == day))}
    out = []
    for task in db.scalars(select(Task).order_by(Task.due_time.is_(None), Task.due_time, Task.title)):
        if applies(task, day):
            d = done.get(task.id)
            out.append(TodayTask(task, users.get(task.assignee_id), d, users.get(d.done_by) if d else None))
    return out


def for_user(items: list[TodayTask], user_id: int) -> list[TodayTask]:
    """As da pessoa + as sem responsável."""
    return [i for i in items if i.task.assignee_id in (None, user_id)]


def toggle(db: Session, task: Task, day: date, user_id: int) -> bool:
    """Marca/desmarca como feita hoje. Devolve True se ficou feita."""
    row = db.scalar(select(TaskDone).where(TaskDone.task_id == task.id, TaskDone.day == day))
    if row is not None:
        db.delete(row)
        return False
    db.add(TaskDone(task_id=task.id, day=day, done_by=user_id, done_at=utcnow()))
    return True
