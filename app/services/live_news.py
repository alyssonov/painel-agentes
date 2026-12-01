"""Novidades para os avisos do navegador (com som): perguntas, vendas e problemas novos.

O navegador pergunta a cada minuto "o que chegou desde a última vez?" e mostra um aviso no
canto da tela (e uma notificação do sistema, se a pessoa liberou). Só leitura e só contagens
e títulos curtos: nada de nome de cliente. Os dados da simulação não geram aviso.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.models import Alert, Order, Question
from app.models.enums import AlertSeverity, AlertStatus, KanbanStatus, QuestionStatus

MAX_LOOKBACK = timedelta(hours=1)  # navegador que ficou fechado: não despeja o dia inteiro


@dataclass
class News:
    now: str
    items: list[dict] = field(default_factory=list)


def news_since(db: Session, since: datetime | None) -> News:
    now = utcnow()
    if since is None:  # primeira consulta da página: só marca o ponto de partida
        return News(now.isoformat())
    since = max(since, now - MAX_LOOKBACK)
    items: list[dict] = []
    questions = db.scalar(select(func.count()).select_from(Question).where(
        Question.created_at > since, Question.is_demo.is_(False), Question.status.in_([QuestionStatus.NEW, QuestionStatus.PROPOSED,
                                                          QuestionStatus.HUMAN]))) or 0
    if questions:
        items.append({"tipo": "pergunta", "titulo": f"{questions} pergunta(s) nova(s) de cliente",
                      "url": "/perguntas"})
    orders = db.scalar(select(func.count()).select_from(Order).where(
        Order.created_at > since, Order.is_demo.is_(False), Order.kanban_status != KanbanStatus.CANCELLED)) or 0
    if orders:
        items.append({"tipo": "venda", "titulo": f"{orders} venda(s) nova(s)", "url": "/pedidos?periodo=hoje"})
    for alert in db.scalars(select(Alert).where(Alert.created_at > since, Alert.is_demo.is_(False), Alert.status == AlertStatus.OPEN,
                                                Alert.severity == AlertSeverity.CRITICAL).limit(3)):
        items.append({"tipo": "urgente", "titulo": alert.title, "url": "/#atencao"})
    return News(now.isoformat(), items)
