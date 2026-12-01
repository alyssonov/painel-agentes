"""Tarefas do dia da equipe."""

from datetime import date

from sqlalchemy import select

from app.models import AuditLog, Task, TaskDone
from app.services.tasks import applies
from app.services.team_stats import team_stats
from tests.conftest import csrf_from, login
from tests.test_permissions import _add


def test_quando_a_tarefa_vale():
    seg, sab = date(2026, 11, 30), date(2026, 12, 5)
    assert applies(Task(title="x", repeat="dias_uteis", is_active=True), seg)
    assert not applies(Task(title="x", repeat="dias_uteis", is_active=True), sab)
    assert applies(Task(title="x", repeat="sab", is_active=True), sab)
    assert applies(Task(title="x", repeat="uma_vez", on_date=seg, is_active=True), seg)
    assert not applies(Task(title="x", repeat="todo_dia", is_active=False), seg)


def test_criar_marcar_e_contar(logged_client, db, user):
    page = logged_client.get("/tarefas?todas=1")
    assert "Nova tarefa" in page.text
    token = csrf_from(page.text)
    logged_client.post("/tarefas/nova", data={"csrf_token": token, "title": "Imprimir etiquetas", "repeat": "todo_dia",
                                              "due_time": "10:00", "assignee": str(user.id)})
    task = db.scalar(select(Task))
    assert task.title == "Imprimir etiquetas" and task.due_time == "10:00"
    assert "Suas tarefas de hoje" in logged_client.get("/").text
    logged_client.post(f"/tarefas/{task.id}/feita", data={"csrf_token": token})
    assert db.scalar(select(TaskDone)).done_by == user.id
    assert "todas feitas" in logged_client.get("/").text
    me = next(p for p in team_stats(db, 7) if p.user_id == user.id)
    assert me.counts["tarefas"] == 1
    logged_client.post(f"/tarefas/{task.id}/feita", data={"csrf_token": token})  # desmarca
    assert db.scalar(select(TaskDone)) is None
    assert {e.event for e in db.scalars(select(AuditLog))} >= {"tarefa.criada", "tarefa.feita", "tarefa.desmarcada"}


def test_so_quem_gerencia_cria(client, db):
    _add(db, "at@loja.com", "atendimento")
    login(client, "at@loja.com")
    page = client.get("/tarefas")
    assert page.status_code == 200 and "Nova tarefa" not in page.text
    r = client.post("/tarefas/nova", data={"csrf_token": csrf_from(page.text), "title": "x", "repeat": "todo_dia"})
    assert r.status_code == 403
