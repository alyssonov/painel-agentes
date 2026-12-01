"""Produtividade da equipe: o que cada pessoa fez no período (só leitura).

Vem do que o painel já registra: decisões nas Ações propostas (tabela ``actions``: quem
aprovou/descartou) e o Histórico (``audit_log``: etiquetas impressas, cadastro de produtos,
conferências de embalagem, tarefas feitas e os dias em que a pessoa usou o painel).
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.tenant import company_of
from app.core.timeutil import to_local
from app.models import Action, AuditLog
from app.models.enums import ActionStatus, ActionType
from app.models.user import User

SUPPORT_TYPES = {ActionType.ANSWER_QUESTION, ActionType.SEND_MESSAGE}
DONE = {ActionStatus.EXECUTED, ActionStatus.SIMULATED, ActionStatus.FAILED}

# Colunas da tabela: chave → (título, explicação).
COLUMNS = {
    "respostas": ("Respostas a clientes", "Perguntas e mensagens pós-venda aprovadas (ou escritas) pela pessoa."),
    "anuncios": ("Preços e anúncios", "Mudanças de preço, texto, situação e compatibilidade aprovadas."),
    "descartadas": ("Sugestões descartadas", "Sugestões dos agentes que a pessoa revisou e não aprovou."),
    "etiquetas": ("Etiquetas impressas", "Pedidos com etiqueta impressa pelo painel."),
    "conferidos": ("Pedidos conferidos", "Pedidos conferidos na tela de embalagem (leitor de código de barras)."),
    "tarefas": ("Tarefas feitas", "Tarefas do dia marcadas como feitas."),
    "produtos": ("Produtos atualizados", "Alterações no cadastro complementar (custo, local, compatibilidade…)."),
    "dias": ("Dias no painel", "Dias em que a pessoa usou o painel no período."),
}


@dataclass
class PersonStats:
    user_id: int
    name: str
    counts: dict[str, int] = field(default_factory=lambda: {k: 0 for k in COLUMNS})

    @property
    def total(self) -> int:
        return sum(v for k, v in self.counts.items() if k != "dias")


def team_stats(db: Session, days: int = 7) -> list[PersonStats]:
    since = utcnow() - timedelta(days=days)
    people = {u.id: PersonStats(u.id, u.name) for u in db.scalars(
        select(User).where(User.company_id == company_of(db)).order_by(User.name))}

    def who(actor: str | None) -> PersonStats | None:
        if not actor or not actor.startswith("user:"):
            return None
        try:
            return people.get(int(actor.split(":", 1)[1]))
        except ValueError:
            return None

    for action in db.scalars(select(Action).where(Action.decided_at >= since)):
        person = who(action.decided_by)
        if person is None:
            continue
        if action.status == ActionStatus.REJECTED:
            person.counts["descartadas"] += 1
        elif action.status in DONE:
            person.counts["respostas" if action.type in SUPPORT_TYPES else "anuncios"] += 1

    active_days: dict[int, set] = defaultdict(set)
    for entry in db.scalars(select(AuditLog).where(AuditLog.at >= since, AuditLog.actor.like("user:%"))):
        person = who(entry.actor)
        if person is None:
            continue
        active_days[person.user_id].add(to_local(entry.at).date())
        if entry.event == "etiqueta.impressa":
            person.counts["etiquetas"] += len((entry.details or {}).get("pedidos") or [])
        elif entry.event == "produto.cadastro_alterado":
            person.counts["produtos"] += 1
        elif entry.event == "conferencia.ok":
            person.counts["conferidos"] += 1
        elif entry.event == "tarefa.feita":
            person.counts["tarefas"] += 1
    for user_id, dates in active_days.items():
        people[user_id].counts["dias"] = len(dates)
    return sorted(people.values(), key=lambda p: (-p.total, p.name))
