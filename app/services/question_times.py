"""Tempo de resposta das perguntas (dica 8 do dono, 04/12/2026). Só leitura.

Para as perguntas respondidas nos últimos DAYS dias: tempo médio entre a pergunta e a resposta,
quantas passaram de SLOW_HOURS horas e em que hora do dia chegam mais perguntas (fuso da loja).
Responder rápido ajuda a vender e conta na reputação dos marketplaces.
"""

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.text import plural
from app.core.timeutil import to_local
from app.models import Question
from app.models.enums import QuestionStatus
from app.services.charts import BarChart, count_chart

DAYS = 30
SLOW_HOURS = 2


def duration_text(minutes: float | None) -> str:
    """"12 min", "1 h 05 min", "2 dias"."""
    if minutes is None:
        return "—"
    m = round(minutes)
    if m < 60:
        return f"{m} min"
    if m < 48 * 60:
        h, rest = divmod(m, 60)
        return f"{h} h {rest:02d} min" if rest else f"{h} h"
    return plural(round(m / 1440), "dia")


@dataclass
class QuestionTimes:
    days: int
    answered: int
    avg_minutes: float | None
    median_minutes: float | None
    slow: int
    per_hour: list[int]          # perguntas que chegaram em cada hora (0 a 23)
    avg_by_hour: list[float | None]
    chart: BarChart

    @property
    def slow_pct(self) -> float | None:
        return self.slow / self.answered * 100 if self.answered else None

    @property
    def peak_hour(self) -> int | None:
        return max(range(24), key=lambda h: self.per_hour[h]) if any(self.per_hour) else None

    @property
    def slowest_hour(self) -> int | None:
        """A hora (com pelo menos 3 perguntas) em que a resposta mais demora."""
        hours = [h for h in range(24) if self.per_hour[h] >= 3 and self.avg_by_hour[h] is not None]
        return max(hours, key=lambda h: self.avg_by_hour[h]) if hours else None

    def avg_text(self) -> str:
        return duration_text(self.avg_minutes)

    def median_text(self) -> str:
        return duration_text(self.median_minutes)

    def hour_avg_text(self, hour: int) -> str:
        return duration_text(self.avg_by_hour[hour])


def question_times(db: Session, *, days: int = DAYS, demo: bool = False) -> QuestionTimes:
    since = utcnow() - timedelta(days=days)
    per_hour = [0] * 24
    sums = [0.0] * 24
    waits = []
    for asked, answered in db.execute(select(Question.asked_at, Question.answered_at).where(
            Question.is_demo.is_(demo), Question.asked_at >= since, Question.answered_at.is_not(None),
            Question.status.in_([QuestionStatus.ANSWERED, QuestionStatus.SIMULATED]))).all():
        minutes = max(0.0, (answered - asked).total_seconds() / 60)
        hour = to_local(asked).hour
        per_hour[hour] += 1
        sums[hour] += minutes
        waits.append(minutes)
    waits.sort()
    avg_by_hour = [sums[h] / per_hour[h] if per_hour[h] else None for h in range(24)]
    median = None
    if waits:
        mid = len(waits) // 2
        median = waits[mid] if len(waits) % 2 else (waits[mid - 1] + waits[mid]) / 2
    tips = [f"{h}h: {plural(per_hour[h], 'pergunta')}" + (f" · resposta em {duration_text(avg_by_hour[h])}"
                                                          if per_hour[h] else "") for h in range(24)]
    chart = count_chart(per_hour, [f"{h}h" for h in range(24)], tips)
    return QuestionTimes(days, len(waits), sum(waits) / len(waits) if waits else None, median,
                         sum(1 for w in waits if w > SLOW_HOURS * 60), per_hour, avg_by_hour, chart)
